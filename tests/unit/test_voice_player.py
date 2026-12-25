"""Nora's own calls to the process that has the player, over real servers: a request has one
identity for all its attempts, is done once, and is told as not done only when that is certain."""

from __future__ import annotations

import asyncio
import base64
from dataclasses import replace

import pytest

from nora.domain.models import ConversationTarget
from nora.domain.ports import SpeakResult
from nora.platform.bridge import calls
from nora.platform.bridge.calls import BridgeEndpoint
from nora.platform.bridge.client import BridgeAdapter
from nora.platform.discord.bridge_control import (
    BridgeControlClient,
    BridgeDiscordAdapter,
    BridgeMusicTool,
    Voiced,
)
from tests.voice_worlds import (
    ASKER,
    GUILD,
    NORA_CREDENTIAL,
    ROOM,
    TEXT_ROOM,
    player_world,
    until,
)

_TARGET = ConversationTarget(
    platform="discord", conversation_id=TEXT_ROOM, conversation_type="group", voice=True,
    voice_room=ROOM)


@pytest.fixture
async def world(tmp_path):
    async with player_world(tmp_path) as both:
        yield both


@pytest.fixture
async def control(world):
    client = BridgeControlClient(BridgeEndpoint(world[1].address, NORA_CREDENTIAL))
    yield client
    await client.close()


class _Speaker:
    """Its synthesis takes as long as a test says."""

    def __init__(self, seconds: float = 0.0) -> None:
        self.seconds, self.paid = seconds, 0

    async def speak(self, *, text: str) -> SpeakResult:
        await asyncio.sleep(self.seconds)
        self.paid += 1
        return SpeakResult(available=True, audio=text.encode(), media_type="audio/mpeg")


def _adapter(world, control, speaker) -> BridgeDiscordAdapter:
    return BridgeDiscordAdapter(
        delegate=BridgeAdapter("discord", BridgeEndpoint(world[1].address, NORA_CREDENTIAL)),
        control=control, speaker=speaker)


async def _say(control, run: str, audio: bytes = b"speech"):
    return await control.speech(GUILD, run, audio, "audio/mpeg")


async def test_the_player_is_asked_and_tells_what_it_did(world, control):
    controller, _player = world
    tool = BridgeMusicTool(control=control)

    async def _asked(name: str, **said):
        told = await getattr(tool, name)(conversation_id=TEXT_ROOM, **said)
        return told.status, told.title, told.queued

    who = {"sender_ids": frozenset({ASKER})}
    assert await _asked("status") == ("nothing_found", None, False)
    assert await _asked("play", query_or_url="a", **who) == ("ok", "Song a", False)
    assert await _asked("play", query_or_url="b", **who) == ("ok", "Song b", True)
    assert await _asked("play", query_or_url="c", **who) == ("ok", "Song c", True)
    assert await _asked("top", position=2) == ("ok", "Song c", False)
    assert await _asked("set_volume", percent=40) == ("ok", None, False)
    assert await _asked("skip") == ("ok", "Song a", False)
    assert await _asked("status") == ("ok", "Song c", False)
    assert await _asked("stop") == ("ok", None, False)
    assert await _asked("skip") == ("nothing_found", None, False)

    assert controller.volume == 40
    assert controller.room == ROOM
    assert [one.address for one in controller.did("play")] == [
        "https://cdn.example/a", "https://cdn.example/c"]


async def test_a_song_asked_for_whose_answer_is_lost_is_added_once(world, control, monkeypatch):
    """Nora waits a little for each attempt, and the way to the song takes longer."""
    monkeypatch.setattr(calls, "_SUBMIT_SECONDS", 0.15)
    controller, player = world
    controller.gate = asyncio.Event()
    asyncio.get_running_loop().call_later(0.6, controller.gate.set)

    told = await BridgeMusicTool(control=control).play(
        conversation_id=TEXT_ROOM, sender_ids=frozenset({ASKER}), query_or_url="a")

    assert (told.status, told.title) == ("ok", "Song a")
    assert player.source.resolved.count("a") == 1
    assert len(controller.did("play")) == 1


async def test_a_song_still_on_its_way_when_nora_gives_up_is_told_as_unknown(
        world, control, monkeypatch):
    monkeypatch.setattr(calls, "_SUBMIT_SECONDS", 0.15)
    controller, _player = world
    control._voice_seconds = 1.0
    controller.gate = asyncio.Event()
    asyncio.get_running_loop().call_later(1.3, controller.gate.set)

    told = await BridgeMusicTool(control=control).play(
        conversation_id=TEXT_ROOM, sender_ids=frozenset({ASKER}), query_or_url="a")

    assert (told.status, told.uncertain) == ("unavailable", True)
    await until(lambda: controller.did("play"))
    assert len(controller.did("play")) == 1


async def test_a_reply_whose_synthesis_takes_longer_than_its_caller_waits_is_not_said_later(
        world, control):
    """The turn is over before the words are sound: nothing was sent, and nothing is."""
    controller, player = world
    await player.hub.join(GUILD, ROOM)
    speaker = _Speaker(seconds=0.4)

    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.1):
            await _adapter(world, control, speaker).send(target=_TARGET, text="hello")
    await asyncio.sleep(0.5)

    assert (speaker.paid, controller.did("say"), player.bridge.actions) == (0, [], [])


@pytest.mark.parametrize("synthesis", [0.0, 0.5])
async def test_a_reply_the_controller_takes_long_over_is_said_once_and_never_written_too(
        world, control, monkeypatch, synthesis):
    monkeypatch.setattr(calls, "_SUBMIT_SECONDS", 0.15)
    controller, player = world
    await player.hub.join(GUILD, ROOM)
    controller.gate = asyncio.Event()
    asyncio.get_running_loop().call_later(synthesis + 0.6, controller.gate.set)

    sent = await _adapter(world, control, _Speaker(synthesis)).send(target=_TARGET, text="hello")

    assert (sent.ok, sent.uncertain) == (True, False)
    assert len(controller.did("say")) == 1
    assert player.bridge.actions == []


async def test_a_reply_still_under_way_when_nora_gives_up_is_unknown_and_never_written(
        world, control, monkeypatch):
    monkeypatch.setattr(calls, "_SUBMIT_SECONDS", 0.15)
    controller, player = world
    await player.hub.join(GUILD, ROOM)
    control._voice_seconds = 1.0
    controller.gate = asyncio.Event()
    asyncio.get_running_loop().call_later(1.3, controller.gate.set)

    sent = await _adapter(world, control, _Speaker()).send(target=_TARGET, text="hello")

    assert (sent.ok, sent.uncertain) == (False, True)
    await until(lambda: controller.did("say"))
    assert (len(controller.did("say")), player.bridge.actions) == (1, [])


async def test_a_reply_for_a_connection_that_has_ended_is_written_and_said_nowhere(
        world, control):
    """The room was left while the reply was made, and another connection began."""
    controller, player = world
    await player.hub.join(GUILD, ROOM)
    seen = await control.player(GUILD)
    controller.restart()
    await player.hub.checked(GUILD)

    told = await _say(control, seen["run"])

    assert (told.ended, told.reason) == (Voiced.REFUSED, "earlier_run")
    assert controller.did("say") == []


async def test_a_reply_to_what_was_heard_in_another_voice_room_is_written(world, control):
    controller, player = world
    await player.hub.join(GUILD, ROOM)
    speaker = _Speaker()

    sent = await _adapter(world, control, speaker).send(
        target=replace(_TARGET, voice_room="999999999999999999"), text="hello")

    assert (sent.ok, speaker.paid, len(player.bridge.actions)) == (True, 0, 1)
    assert controller.did("say") == []


async def test_moved_before_the_answer_it_is_written_and_what_is_heard_there_is_answered_there(
        world, control):
    controller, player = world
    await player.hub.join(GUILD, ROOM)
    speaker = _Speaker()
    controller.move("333333333333333333")

    sent = await _adapter(world, control, speaker).send(target=_TARGET, text="hello")
    assert (sent.ok, speaker.paid, len(player.bridge.actions)) == (True, 0, 1)
    assert controller.did("say") == []

    there = replace(_TARGET, voice_room="333333333333333333")
    assert (await _adapter(world, control, speaker).send(target=there, text="hello")).ok
    assert (len(controller.did("say")), len(player.bridge.actions)) == (1, 1)


async def test_without_a_connection_a_reply_is_written_and_no_sound_is_paid_for(world, control):
    controller, player = world
    speaker = _Speaker()

    sent = await _adapter(world, control, speaker).send(target=_TARGET, text="hello")

    assert (sent.ok, speaker.paid, len(player.bridge.actions)) == (True, 0, 1)
    assert controller.did("say") == []


async def test_a_reply_sent_again_after_the_process_began_anew_is_not_said_again(world):
    controller, player = world
    await player.hub.join(GUILD, ROOM)
    body = {"id": "reply-1", "kind": "say", "subject": GUILD, "run": controller.run,
            "media_type": "audio/mpeg", "audio": base64.b64encode(b"speech").decode()}
    first = await player.ask(body, NORA_CREDENTIAL)
    await player.start()
    await player.hub.adopt_boot_voice_sessions([GUILD])

    again = await player.ask(body, NORA_CREDENTIAL)

    assert (first["outcome"], again["outcome"]) == ("complete", "complete")
    assert len(controller.did("say")) == 1


async def test_a_bridge_that_is_not_there_did_nothing_and_a_lost_one_may_have(world, control):
    controller, player = world
    await player.hub.join(GUILD, ROOM)
    away = BridgeControlClient(BridgeEndpoint("http://127.0.0.1:1", NORA_CREDENTIAL))
    try:
        assert (await _say(away, controller.run)).ended is Voiced.REFUSED
    finally:
        await away.close()

    controller.loses = 1000
    assert (await _say(control, controller.run)).ended is Voiced.UNKNOWN
    assert len(controller.did("say")) == 1


@pytest.mark.parametrize(("change", "reason"), [
    ({"room": f"{GUILD}/777777777777777777"}, "room_not_admitted"),
    ({"room": "888888888888888888/1"}, "room_not_admitted"),
    ({"accounts": ["999999999999999999"]}, "asker_not_admitted")])
async def test_only_somebody_admitted_asks_for_music_and_only_in_the_servers_own_room(
        world, change, reason):
    controller, player = world

    told = await player.ask({
        "id": "x", "kind": "add", "subject": GUILD, "room": TEXT_ROOM, "accounts": [ASKER],
        "wanted": "a", **change}, NORA_CREDENTIAL)
    record = await player.ask(path="/v1/voice/operations/x", credential=NORA_CREDENTIAL)

    assert told["outcome"] == "denied"
    assert record["payload"]["reason"] == reason
    assert controller.asked == []


async def test_a_server_without_a_room_she_may_act_in_hears_nothing_from_her(world, control):
    controller, player = world
    await player.hub.join(GUILD, ROOM)
    player.rooms.clear()

    assert (await _say(control, controller.run)).ended is Voiced.REFUSED
    assert controller.did("say") == []


async def test_a_sound_that_is_none_is_refused_before_the_controller(world, control):
    controller, player = world
    await player.hub.join(GUILD, ROOM)

    told = await player.ask({
        "id": "x", "kind": "say", "subject": GUILD, "run": controller.run,
        "media_type": "audio/mpeg", "audio": "%%%"}, NORA_CREDENTIAL)

    assert (told["outcome"], told["payload"]["reason"]) == ("rejected", "broken_sound")


async def test_a_controller_that_began_anew_plays_on_after_the_next_request(world, control):
    controller, player = world
    tool = BridgeMusicTool(control=control)
    for song in ("a", "b"):
        await tool.play(conversation_id=TEXT_ROOM, sender_ids=frozenset({ASKER}),
                        query_or_url=song)
    controller.restart()

    assert (await tool.skip(conversation_id=TEXT_ROOM)).title == "Song a"

    assert controller.did("play")[-1].address == "https://cdn.example/b"
    assert player.hub.expected_playback_id(GUILD) == controller.playback
    assert (await control.player(GUILD))["run"] == controller.run


async def test_a_sound_that_was_stopped_stays_stopped_though_the_controller_began_anew(
        world, control):
    controller, player = world
    tool = BridgeMusicTool(control=control)
    await tool.play(conversation_id=TEXT_ROOM, sender_ids=frozenset({ASKER}), query_or_url="a")
    controller.restart()

    assert (await tool.stop(conversation_id=TEXT_ROOM)).status == "ok"

    assert controller.playback is None
    assert len(controller.did("play")) == 1
    assert await player.stores[1].get(GUILD) is None
