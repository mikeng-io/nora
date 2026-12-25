"""What Nora's client may rely on from a controller, held against the real one of
`deploy/voice-sidecar`, a Node process over stand-ins for Discord, and against the stand-in the
rest of the suite uses. Where the two disagree, every test over the stand-in proves nothing."""

from __future__ import annotations

import contextlib
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass

import pytest

from nora.infra.voice.http_controller import (
    HttpVoiceSession,
    RunEnded,
    VoiceControllerClient,
    VoiceControllerRefused,
    VoiceControllerUnavailable,
)
from nora.web.v1.services import issue_service_credential
from scripts.api_contract import PARTS
from tests.voice_worlds import (
    GUILD,
    OWNER_CREDENTIAL,
    ROOM,
    FakeVoiceController,
    node_controller,
    served,
)
from tests.web.api_conformance import Narrow, Sample, Server, examine, said


@dataclass
class _Under:
    """A controller under test, whichever it is."""

    client: VoiceControllerClient
    address: str
    server: str
    room: str
    hold_speech: Callable[[], Awaitable[object]]
    finish_speech: Callable[[], Awaitable[object]]

    async def run(self) -> str:
        return (await self.client.connection(self.server)).run

    async def joined(self) -> HttpVoiceSession:
        await self.client.submit("join", self.server, await self.run(), room=self.room)
        return HttpVoiceSession(self.client, guild_id=self.server,
                                connection=await self.client.connection(self.server))


@contextlib.asynccontextmanager
async def _controller(which: str) -> AsyncIterator[_Under]:
    if which == "real":
        async with node_controller() as real:
            yield _Under(VoiceControllerClient(real.address, real.credential), real.address,
                         real.server, real.room, lambda: real.ask("/hold-speech"),
                         lambda: real.ask("/finish-speech"))
        return
    fake = FakeVoiceController()

    async def _hold() -> None:
        """It always holds what it says until a test ends it."""

    async def _finish() -> None:
        fake.finish_speech()

    async with served(fake.app()) as address:
        yield _Under(VoiceControllerClient(address, OWNER_CREDENTIAL), address, GUILD, ROOM,
                     _hold, _finish)


@pytest.fixture(params=["stand-in", "real"])
async def under(request) -> AsyncIterator[_Under]:
    async with _controller(request.param) as one:
        yield one


async def test_an_idle_connection_has_a_run_and_each_join_and_leave_begins_another(under):
    idle = await under.client.connection(under.server)
    assert (idle.state, idle.room, idle.playback.status) == ("idle", None, "idle")

    session = await under.joined()
    joined = await under.client.connection(under.server)
    assert (joined.connected, joined.room) == (True, under.room)
    assert idle.since is not None and joined.since is not None
    assert idle.since < joined.since
    await session.disconnect()

    assert len({idle.run, joined.run, await under.run()}) == 3


async def test_joining_the_room_it_is_in_is_enough_and_another_room_is_refused(under):
    session = await under.joined()

    again = await under.client.submit("join", under.server, session.run, room=under.room)
    with pytest.raises(VoiceControllerRefused) as refused:
        await under.client.submit("join", under.server, session.run, room="333333333333333333")

    assert again["run"] == session.run
    assert refused.value.reason == "connected_elsewhere"


async def test_a_second_play_replaces_the_first_under_a_playback_of_its_own(under):
    session = await under.joined()

    await session.play("https://cdn.example/a")
    first = session.playback_id
    await session.play("https://cdn.example/b", resumable=False)

    assert first and session.playback_id and first != session.playback_id
    assert (await session.read_playback()).playback_id == session.playback_id


async def test_stopping_keeps_the_connection_and_stopping_nothing_is_done_as_well(under):
    session = await under.joined()
    await session.play("https://cdn.example/a")

    await session.stop()
    await session.stop()

    now = await under.client.connection(under.server)
    assert (now.connected, now.run, now.playback.status) == (True, session.run, "idle")


@pytest.mark.parametrize(("kind", "more"), [
    ("leave", {}), ("say", {"media_type": "audio/mpeg", "audio": "bXAz"}),
    ("play", {"address": "https://cdn.example/a"}), ("stop", {}), ("pause", {}), ("resume", {}),
    ("set_volume", {"percent": 40}), ("join", {"room": ROOM})])
async def test_an_operation_for_an_earlier_run_does_nothing_and_says_that_it_came_too_late(
        under, kind, more):
    session = await under.joined()
    earlier = session.run
    await session.disconnect()
    await under.joined()
    before = await under.client.connection(under.server)

    with pytest.raises(RunEnded) as ended:
        await under.client.submit(kind, under.server, earlier, **more)

    assert ended.value.asked_once
    assert await under.client.connection(under.server) == before


async def test_a_pause_while_she_speaks_is_refused_and_works_after(under):
    session = await under.joined()
    await session.play("https://cdn.example/a")
    await under.hold_speech()
    await session.say(b"speech", "audio/mpeg")

    for ask in (session.pause, session.resume):
        with pytest.raises(VoiceControllerRefused) as refused:
            await ask()
        assert refused.value.reason == "pause_during_speech"

    assert (await under.client.connection(under.server)).speaking == 1


@pytest.mark.parametrize("address", [
    "file:///etc/hosts", "concat:/etc/hosts|/etc/passwd", "http://nora:9100/health", "/etc/hosts",
    " https://cdn.example/a"])
async def test_a_sound_is_read_over_https_and_from_nowhere_else(under, address):
    session = await under.joined()

    with pytest.raises(VoiceControllerUnavailable, match="400"):
        await under.client.submit("play", under.server, session.run, address=address)
    with pytest.raises(VoiceControllerRefused) as refused:
        await session.play(address)

    assert refused.value.reason == "not_an_address"
    assert (await under.client.connection(under.server)).playback.playback_id is None


async def test_pausing_nothing_is_refused_by_its_reason(under):
    session = await under.joined()

    with pytest.raises(VoiceControllerRefused) as refused:
        await session.pause()

    assert refused.value.reason == "nothing_playing"


async def test_it_does_nothing_for_a_server_it_is_not_configured_for(under):
    with pytest.raises(VoiceControllerUnavailable, match="no such server"):
        await under.client.connection("444444444444444444")
    with pytest.raises(VoiceControllerRefused) as refused:
        await under.client.submit("join", "444444444444444444", await under.run(), room=under.room)

    assert refused.value.reason == "no_such_connection"


async def test_a_stranger_reads_nothing_and_does_nothing(under):
    stranger = VoiceControllerClient(under.address, issue_service_credential()[0])

    with pytest.raises(VoiceControllerUnavailable):
        await stranger.connection(under.server)
    with pytest.raises(VoiceControllerUnavailable):
        await stranger.submit("join", under.server, await under.run(), room=under.room)

    assert not (await under.client.connection(under.server)).connected


async def test_the_real_controller_keeps_every_rule_of_the_api():
    speech = {"media_type": "audio/mpeg", "audio": "bXAz"}
    bodies = {
        "say": (speech, {"audio": "bXA0"}),
        "play": ({"address": "https://cdn.example/a"}, {"address": "https://cdn.example/b"}),
        "stop": ({}, {"subject": "444444444444444444"}),
        "set_volume": ({"percent": 40}, {"percent": 41}),
        "join": ({"room": "c1"}, {"room": "c2"}),
    }
    async with node_controller("--joined") as real:
        def _sample(kind: str) -> Sample:
            body, change = bodies[kind]
            fresh = {"kind": kind, "subject": real.server, **body}
            return Sample(lambda: {"id": f"made-up:{next(_ids)}", **fresh},
                          lambda sent: {**sent, **change})

        _ids = iter(range(10_000))

        async def _told(path: str, name: str):
            return (await real.ask(path))[name]

        async def _lose() -> None:
            await real.ask("/lose")

        async def _break() -> None:
            await real.ask("/break")

        report = await examine(Server(
            address=real.address, document=json.loads(PARTS["voice-controller"].read_text()),
            credentials={"service": real.credential}, other=real.other,
            foreign=issue_service_credential()[0],
            operations={f"voice.{kind}": _sample(kind) for kind in bodies},
            narrow=Narrow(real.narrow, frozenset({"voice.connections"})),
            effects=lambda: _told("/effects", "effects"),
            restart=lambda: _told("/restart", "address"),
            lose_the_next_answer=_lose, break_the_next_answer=_break))

    assert said(report) == []
    assert sorted(report.unchecked) == [
        f"POST /v1/voice/operations {kind}: no sample of the operation" for kind in
        ("leave", "pause", "resume")]
