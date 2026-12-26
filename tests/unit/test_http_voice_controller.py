"""How Nora's client asks a controller: one identity for all attempts of a request, a run that has
ended told apart from an answer that was lost, and nothing it cannot prove told as not done."""

from __future__ import annotations

import asyncio
import contextlib

import aiohttp
import pytest
from aiohttp import web

from nora.infra.voice.http_controller import (
    HttpVoiceSession,
    RunEnded,
    VoiceControllerClient,
    VoiceControllerRefused,
    VoiceControllerUnavailable,
    VoiceControllerUncertain,
)
from tests.voice_worlds import GUILD, OWNER_CREDENTIAL, ROOM, FakeVoiceController, served, until


@pytest.fixture
async def world():
    fake = FakeVoiceController()
    async with served(fake.app()) as address:
        yield fake, VoiceControllerClient(
            address, OWNER_CREDENTIAL, attempt_seconds=5.0, request_seconds=20.0)


async def _joined(fake: FakeVoiceController, client: VoiceControllerClient) -> HttpVoiceSession:
    await client.submit("join", GUILD, fake.run, room=ROOM)
    return HttpVoiceSession(client, guild_id=GUILD, connection=await client.connection(GUILD))


def _of_little_patience(client: VoiceControllerClient, *, request_seconds: float,
                        ) -> VoiceControllerClient:
    return VoiceControllerClient(
        client._base_url, OWNER_CREDENTIAL, attempt_seconds=0.3, request_seconds=request_seconds)


async def _raises(ask) -> Exception:
    with pytest.raises(Exception) as raised:
        await ask
    return raised.value


async def test_a_reply_whose_answer_is_lost_twice_is_said_once(world):
    fake, client = world
    session = await _joined(fake, client)
    fake.asked.clear()
    fake.loses = 2

    await session.say(b"speech", "audio/mpeg")

    assert len(fake.did("say")) == 1
    assert len(fake.asked) == 3
    assert len(set(fake.asked)) == 1


async def test_a_reply_that_takes_longer_than_one_attempt_is_said_once_and_waited_for(world):
    fake, client = world
    session = await _joined(fake, client)
    session._client = _of_little_patience(client, request_seconds=20.0)
    fake.gate = asyncio.Event()
    asyncio.get_running_loop().call_later(0.8, fake.gate.set)

    await session.say(b"speech", "audio/mpeg")

    assert len(fake.did("say")) == 1


async def test_a_play_still_under_way_when_the_caller_gives_up_is_unknown_and_happens_once(world):
    fake, client = world
    session = await _joined(fake, client)
    session._client = _of_little_patience(client, request_seconds=1.0)
    fake.gate = asyncio.Event()

    with pytest.raises(VoiceControllerUncertain):
        await session.play("https://cdn.example/a")
    fake.gate.set()
    await until(lambda: fake.did("play"))

    assert len(fake.did("play")) == 1


async def test_a_reply_for_a_connection_that_ended_meanwhile_is_never_said_on_the_next_one(world):
    fake, client = world
    session = await _joined(fake, client)
    fake.restart()

    with pytest.raises(RunEnded) as ended:
        await session.say(b"speech", "audio/mpeg")

    assert ended.value.asked_once
    assert fake.did("say") == []


async def test_a_play_goes_on_with_the_connection_that_took_the_place_of_the_one_it_knew(world):
    fake, client = world
    session = await _joined(fake, client)
    fake.restart()

    await session.play("https://cdn.example/a", resumable=False)

    (played,) = fake.did("play")
    assert (played.run, played.address, played.seekable) == (
        fake.run, "https://cdn.example/a", False)
    assert (session.run, session.playback_id) == (fake.run, fake.playback)


async def test_a_play_without_a_connection_any_more_brings_no_sound_back(world):
    fake, client = world
    session = await _joined(fake, client)
    fake.restart(connected=False)

    with pytest.raises(RunEnded):
        await session.play("https://cdn.example/a")

    assert fake.did("play") == []


async def test_stopping_and_leaving_a_connection_that_ended_are_done(world):
    fake, client = world
    session = await _joined(fake, client)
    await session.play("https://cdn.example/a")
    fake.restart()

    await session.stop()
    await session.disconnect()

    assert session.playback_id is None
    assert fake.room == ROOM, "the connection that is there now is somebody else's to end"


@pytest.mark.parametrize("kind", ["stop", "disconnect"])
async def test_after_a_move_a_stop_holds_also_when_somebody_else_saw_the_move_first(
        world, monkeypatch, kind):
    """The watch looks between the controller's «that run has ended» and its reading here."""
    fake, client = world
    session = await _joined(fake, client)
    await session.play("https://cdn.example/a")
    submit = client.submit

    async def _overtaken(*args, **said):
        try:
            return await submit(*args, **said)
        except RunEnded:
            await session.read_playback()
            raise

    monkeypatch.setattr(client, "submit", _overtaken)
    fake.move("333333333333333333")

    await getattr(session, kind)()

    assert fake.playback is None
    assert (fake.room is None) is (kind == "disconnect")


async def test_a_refusal_keeps_its_reason_and_is_not_asked_again(world):
    fake, client = world
    session = await _joined(fake, client)
    fake.asked.clear()

    refused = await _raises(session.pause())

    assert isinstance(refused, VoiceControllerRefused)
    assert refused.reason == "nothing_playing"
    assert len(fake.asked) == 1


async def test_a_controller_that_is_not_there_did_nothing():
    client = VoiceControllerClient("http://127.0.0.1:1", OWNER_CREDENTIAL)

    assert type(await _raises(client.connection(GUILD))) is VoiceControllerUnavailable
    assert type(await _raises(client.submit("stop", GUILD, "run"))) is VoiceControllerUnavailable


async def test_one_that_was_reached_and_then_refuses_the_caller_may_have_done_it():
    """It ended after the first attempt and began again with other settings."""
    answers = [None, web.json_response({"error": "unauthorized"}, status=401)]

    async def _answer(request: web.Request) -> web.StreamResponse:
        if (answer := answers.pop(0)) is None:
            request.transport.abort()
            return web.Response()
        return answer

    app = web.Application()
    app.router.add_post("/v1/voice/operations", _answer)
    async with served(app) as address:
        client = VoiceControllerClient(address, OWNER_CREDENTIAL)
        assert isinstance(await _raises(client.submit("say", GUILD, "run")),
                          VoiceControllerUncertain)


async def test_an_answer_that_is_not_the_contracts_is_no_connection():
    async def _answer(_request: web.Request) -> web.Response:
        return web.Response(text="not json")

    app = web.Application()
    app.router.add_get("/v1/voice/connections", _answer)
    async with served(app) as address:
        assert isinstance(await _raises(
            VoiceControllerClient(address, OWNER_CREDENTIAL).connection(GUILD)),
            VoiceControllerUnavailable)


@pytest.mark.parametrize(("said", "percent"), [(0.5, 50), (2.0, 200), (9.0, 200), (-1.0, 0)])
async def test_the_players_volume_is_told_in_percent(world, said, percent):
    fake, client = world
    session = await _joined(fake, client)

    await session.set_volume(said)

    assert fake.volume == percent


async def test_what_sounds_is_read_as_the_player_judges_it(world):
    fake, client = world
    session = await _joined(fake, client)
    await session.play("https://cdn.example/a")

    reading = await session.read_playback()

    assert (reading.reachable, reading.status, reading.playback_id, reading.autopaused) == (
        True, "playing", session.playback_id, False)


async def test_a_controller_that_does_not_answer_proves_nothing_about_the_sound(world):
    _fake, client = world
    session = await _joined(*world)
    client._base_url = "http://127.0.0.1:1"

    assert not (await session.read_playback()).reachable


async def test_a_caller_that_goes_away_does_not_end_what_it_asked_for(world):
    fake, client = world
    session = await _joined(fake, client)
    fake.gate = asyncio.Event()
    leaving = asyncio.create_task(session.say(b"speech", "audio/mpeg"))
    await asyncio.sleep(0.1)
    leaving.cancel()
    with contextlib.suppress(asyncio.CancelledError, aiohttp.ClientError):
        await leaving

    fake.gate.set()
    await until(lambda: fake.did("say"))

    assert len(fake.did("say")) == 1
