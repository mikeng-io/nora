"""What a controller reports moves the player on once: sent again, sent late or after a failure, and
only by the controller."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import pytest

from nora.voice.adapters import player as player_module
from nora.voice.adapters.player import VoiceEvents
from tests.voice_worlds import (
    GUILD,
    NORA_CREDENTIAL,
    ROOM,
    TEXT_ROOM,
    player_world,
)


@pytest.fixture
async def world(tmp_path):
    async with player_world(tmp_path) as both:
        yield both


async def _playing(world, *songs: str) -> str:
    """The songs asked for, the first of them playing; its playback."""
    controller, player = world
    for number, song in enumerate(songs):
        told = await player.ask({
            "id": f"add-{number}", "kind": "add", "subject": GUILD, "room": TEXT_ROOM,
            "accounts": ["666666666666666666"], "wanted": song}, NORA_CREDENTIAL)
        assert told["outcome"] == "complete", told
    return controller.playback


async def _now(player) -> tuple[str, str | None, list[str]]:
    (told,) = (await player.ask(path="/v1/voice/lists", credential=NORA_CREDENTIAL))[
        "payload"]["items"]
    return (told["state"], (told["now"] or {}).get("title"),
            [song["title"] for song in told["next"]])


async def test_a_song_that_ended_goes_on_to_the_next_once_however_often_it_is_told(world):
    controller, player = world
    playback = await _playing(world, "a", "b", "c")

    first = await player.report("track_finished", id="ended", playback=playback)
    again = await player.report("track_finished", id="ended", playback=playback)

    assert first["outcome"] == "complete"
    assert again["payload"] == first["payload"]
    assert await _now(player) == ("playing", "Song b", ["Song c"])
    assert len(controller.did("play")) == 2


async def test_an_event_told_again_to_a_process_that_started_anew_is_still_one(world):
    _, player = world
    playback = await _playing(world, "a", "b", "c")
    await player.report("track_finished", id="ended", playback=playback, generation="g")
    await player.start()

    again = await player.report("track_finished", id="ended", playback=playback, generation="g")

    assert again["outcome"] == "complete"
    assert [song.title for song in await player.stores[0].queue_for(GUILD)] == ["Song c"]


@pytest.mark.parametrize("playback", ["another", None])
async def test_the_end_of_a_song_that_was_gone_past_changes_nothing(world, playback):
    _, player = world
    await _playing(world, "a", "b")

    told = await player.report("track_finished", playback=playback)

    assert (told["outcome"], told["payload"]["reason"]) == ("complete", "nothing_changed")
    assert await _now(player) == ("playing", "Song a", ["Song b"])


async def test_a_song_that_failed_to_start_is_tried_again_and_does_not_empty_the_list(world):
    controller, player = world
    playback = await _playing(world, "a", "b")

    told = await player.report("stream_failed", playback=playback, reason="ffmpeg_exit_1")

    assert told["outcome"] == "complete"
    assert await _now(player) == ("playing", "Song a", ["Song b"])
    assert player.source.refreshed == 1
    assert len(controller.did("play")) == 2


async def test_a_lost_connection_ends_its_session_and_never_the_one_that_came_after(world):
    controller, player = world
    await _playing(world, "a")
    earlier = player.hub.generation_for(GUILD)
    controller.restart()
    await player.hub.checked(GUILD)

    await player.report("connection_lost", generation=earlier)
    assert player.hub.generation_for(GUILD) == controller.run

    await player.report("connection_lost", generation=controller.run)
    assert player.hub.session_for(GUILD) is None
    assert (await _now(player))[0] == "idle"


async def test_a_room_everybody_left_is_left_and_only_on_the_word_of_the_connection_there_is(world):
    controller, player = world
    await player.hub.join(GUILD, ROOM)

    await player.report("room_emptied", generation="earlier", room=ROOM)
    assert controller.room == ROOM

    await player.report("room_emptied", room=ROOM)
    assert (controller.room, player.hub.session_for(GUILD)) == (None, None)


async def test_an_event_that_could_not_be_applied_is_applied_later_and_waited_for(
        world, monkeypatch, caplog):
    """The list's store is away for a moment. The controller is told `pending` until it is done,
    never that it is done or was refused."""
    monkeypatch.setattr(player_module, "_FIRST_PAUSE_SECONDS", 0.05)
    _, player = world
    playback = await _playing(world, "a", "b")
    real, away = player.manager.on_track_finished, [True]
    asked_on, back = asyncio.Event(), asyncio.Event()

    async def _sometimes(*args, **said):
        if away and away.pop():
            raise RuntimeError("the store is away")
        asked_on.set()
        await back.wait()
        return await real(*args, **said)

    monkeypatch.setattr(player.manager, "on_track_finished", _sometimes)
    with caplog.at_level(logging.ERROR):
        first = asyncio.create_task(
            player.report("track_finished", id="ended", playback=playback))
        await asyncio.wait_for(asked_on.wait(), 20)
        meanwhile = await player.report("track_finished", id="ended", playback=playback)
        back.set()

    assert meanwhile["outcome"] == "pending"
    assert (await first)["outcome"] == "complete"
    assert await _now(player) == ("playing", "Song b", [])


async def test_only_the_controller_reports_and_it_asks_for_nothing(world):
    controller, player = world
    await _playing(world, "a")

    by_nora = await player.report("connection_lost", credential=NORA_CREDENTIAL)
    by_controller = await player.ask({
        "id": "x", "kind": "clear", "subject": GUILD, "room": TEXT_ROOM})
    read = await player.ask(path="/v1/voice/lists")

    assert (by_nora["status"], by_controller["status"], read["status"]) == (404, 404, 404)
    assert (await _now(player))[0] == "playing"
    assert controller.did("stop") == []


async def test_an_event_of_a_server_nobody_configured_is_refused_and_leaves_no_trace(world):
    _, player = world

    told = await player.report("speech_finished", server="444444444444444444")

    assert (told["outcome"], told["payload"]["reason"]) == ("rejected", "no_such_connection")
    assert player.hub._last_event == {}


async def test_events_that_went_missing_are_told_in_the_log(world, caplog):
    _, player = world

    for number in (1, 4):
        assert (await player.report("speech_finished", number=number))["outcome"] == "complete"

    assert "2 are missing before number 4" in caplog.text


async def test_without_a_player_a_lost_connection_still_ends_the_session(world):
    _, player = world
    await player.hub.join(GUILD, ROOM)
    events = VoiceEvents(None, player.hub)
    def _lost(generation):
        return SimpleNamespace(payload=SimpleNamespace(
            id="e", event="connection_lost", subject=GUILD, generation=generation,
            number=1, room=None))

    assert (await events.effect(_lost("earlier"))).reason == "nothing_changed"
    assert player.hub.session_for(GUILD) is not None
    assert (await events.effect(_lost(player.hub.generation_for(GUILD)))).reason is None
    assert player.hub.session_for(GUILD) is None
