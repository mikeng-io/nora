"""What the player does when the controller or its own process starts anew, or when nobody knows how
a request ended: a song that played may go on where somebody hears it, and one that was paused,
stopped or has ended never starts by itself."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from nora.domain.api import OperationOutcome
from nora.domain.operation_records import Ended
from nora.infra.voice.hub import Spoken
from tests.voice_worlds import (
    ASKER,
    GUILD,
    NORA_CREDENTIAL,
    ROOM,
    TEXT_ROOM,
    player_world,
)

A, B = "https://cdn.example/a", "https://cdn.example/b"


@pytest.fixture
async def world(tmp_path):
    async with player_world(tmp_path) as both:
        yield both


async def _ask(player, kind: str, **said):
    in_room = {} if kind in ("pause", "resume") else {"room": TEXT_ROOM}
    on_run = {} if in_room else {"run": player.hub.generation_for(GUILD)}
    told = await player.ask({"id": f"{kind}-{len(said)}-{asyncio.get_running_loop().time()}",
                             "kind": kind, "subject": GUILD, **in_room, **on_run, **said},
                            NORA_CREDENTIAL)
    return told["outcome"]


async def _add(player, *songs: str) -> None:
    for song in songs:
        assert await _ask(player, "add", accounts=[ASKER], wanted=song) == "complete"


async def _list(player) -> dict:
    (told,) = (await player.ask(path="/v1/voice/lists", credential=NORA_CREDENTIAL))[
        "payload"]["items"]
    return told


async def _now(player) -> tuple[str, str | None, list[str]]:
    told = await _list(player)
    return (told["state"], (told["now"] or {}).get("title"),
            [song["title"] for song in told["next"]])


async def _looks(player, times: int = 3) -> None:
    """The watch looks, as it does every 30 seconds."""
    for _ in range(times):
        await player.manager.reconcile_liveness()


def _played(controller) -> list[str]:
    return [one.address for one in controller.did("play")]


# The controller starts anew.


async def test_a_song_that_played_goes_on_once_and_its_end_still_counts(world):
    controller, player = world
    await _add(player, "a", "b")
    controller.restart()

    await _looks(player)
    assert _played(controller) == [A, A]

    await player.report("track_finished", playback=controller.playback)
    assert _played(controller) == [A, A, B]


async def test_a_paused_song_stays_silent_until_somebody_resumes_it(world):
    controller, player = world
    await _add(player, "a", "b")
    assert await _ask(player, "pause") == "complete"
    controller.restart()

    await _looks(player)
    assert _played(controller) == [A]
    assert await _now(player) == ("paused", "Song a", ["Song b"])

    assert await _ask(player, "resume") == "complete"
    assert _played(controller) == [A, A]
    assert await _now(player) == ("playing", "Song a", ["Song b"])


async def test_a_paused_song_whose_stream_broke_off_is_not_begun_again(world):
    controller, player = world
    await _add(player, "a", "b")
    await _ask(player, "pause")

    await player.report("stream_failed", playback=controller.playback, reason="ffmpeg_exit_1")

    assert _played(controller) == [A]
    assert await _now(player) == ("paused", "Song a", ["Song b"])


async def test_a_stopped_song_never_starts(world):
    controller, player = world
    await _add(player, "a", "b")
    await _ask(player, "clear")
    controller.restart()

    await _looks(player)

    assert _played(controller) == [A]


async def test_nothing_starts_in_an_empty_room_and_it_goes_on_when_somebody_is_back(world):
    controller, player = world
    await _add(player, "a")
    controller.restart()

    player.people = [SimpleNamespace(bot=True)]
    await _looks(player)
    player.gateway = False  # nobody can tell who is there
    await _looks(player)
    assert _played(controller) == [A]

    player.people, player.gateway = [SimpleNamespace(bot=False)], True
    await _looks(player)
    assert _played(controller) == [A, A]


async def test_a_song_that_ended_unheard_of_goes_on_to_the_next_and_not_from_its_start(world):
    controller, player = world
    await _add(player, "a", "b")
    ended, controller.playback = controller.playback, None

    await _looks(player, 1)
    assert _played(controller) == [A, B]

    await player.report("track_finished", playback=ended)
    assert await _now(player) == ("playing", "Song b", [])

    controller.playback = None
    await _looks(player)
    assert _played(controller) == [A, B]


async def test_what_the_watch_saw_of_a_song_is_not_held_against_the_next_one(world):
    """The end is told between the look and what follows from it."""
    controller, player = world
    await _add(player, "a", "b", "c")
    ended, controller.playback = controller.playback, None
    look = player.manager._watch._read_playback

    async def _overtaken(guild: str):
        seen = await look(guild)
        await player.report("track_finished", playback=ended)
        return seen

    player.manager._watch._read_playback = _overtaken
    await _looks(player, 1)

    assert await _now(player) == ("playing", "Song b", ["Song c"])


@pytest.mark.parametrize("paused", [False, True])
async def test_music_whose_connection_does_not_come_back_ends(world, paused):
    controller, player = world
    await _add(player, "a", "b")
    if paused:
        await _ask(player, "pause")
    controller.restart(connected=False)

    await _looks(player, 1)
    assert (await _now(player))[1] == "Song a"  # it may just be on its way back

    await _looks(player, 1)
    assert await _now(player) == ("idle", None, [])
    assert _played(controller) == [A]


async def test_a_song_on_its_way_is_not_taken_for_one_that_ended(world):
    controller, player = world
    controller.gate = asyncio.Event()
    asking = asyncio.create_task(_ask(player, "add", accounts=[ASKER], wanted="a"))
    controller.room = ROOM  # she is there already, and it is the song that takes long
    await asyncio.sleep(0.2)

    await _looks(player)
    controller.gate.set()

    assert await asking == "complete"
    assert _played(controller) == [A]


async def test_music_is_not_carried_into_another_voice_room(world):
    controller, player = world
    await _add(player, "a", "b")
    controller.room = "333333333333333333"
    controller.restart()

    await _looks(player)

    assert _played(controller) == [A]
    assert controller.room == "333333333333333333"


async def _rejoined_elsewhere(controller, player) -> str:
    """Her connection was lost, and somebody has her join another voice room."""
    elsewhere = "333333333333333333"
    controller.restart(connected=False)
    assert await player.hub.checked(GUILD) is None
    await player.hub.join(GUILD, elsewhere)
    return elsewhere


async def test_music_of_a_room_she_has_left_ends_when_she_is_in_another(world):
    controller, player = world
    await _add(player, "a", "b")
    elsewhere = await _rejoined_elsewhere(controller, player)
    player.people = []  # everybody went along

    await _looks(player, 1)

    assert await _now(player) == ("idle", None, [])
    assert (_played(controller), controller.room) == ([A], elsewhere)


async def test_a_song_asked_for_in_her_new_room_plays_there_at_once(world):
    """Before the watch has looked: it does not wait behind the music of the room before."""
    controller, player = world
    await _add(player, "a", "c")
    player.tool.asker_in = await _rejoined_elsewhere(controller, player)

    await _add(player, "b")

    assert await _now(player) == ("playing", "Song b", [])
    assert (_played(controller), controller.room) == ([A, B], player.tool.asker_in)


# Somebody moves her to another voice room.

ELSEWHERE = "333333333333333333"


def _moved(controller, player) -> None:
    controller.move(ELSEWHERE)
    player.voice_room = player.tool.asker_in = ELSEWHERE


@pytest.mark.parametrize("paused", [False, True])
async def test_moved_her_music_its_list_and_its_pause_come_along(world, paused):
    controller, player = world
    await _add(player, "a", "b")
    if paused:
        await _ask(player, "pause")
    _moved(controller, player)

    told = await _list(player)
    assert (told["run"], told["room"]["id"]) == (controller.run, ELSEWHERE)
    await _looks(player)
    assert await _now(player) == ("paused" if paused else "playing", "Song a", ["Song b"])
    assert (_played(controller), controller.paused) == ([A], paused)

    if paused:
        assert await _ask(player, "resume") == "complete"
    await _add(player, "c")
    await player.report("track_finished", playback=controller.playback)
    assert (_played(controller), controller.room) == ([A, B], ELSEWHERE)


async def test_moved_before_anybody_looked_she_can_still_be_stopped(world):
    controller, player = world
    await _add(player, "a", "b")
    _moved(controller, player)

    assert await _ask(player, "clear") == "complete"

    assert (controller.playback, controller.room) == (None, ELSEWHERE)


async def test_moved_before_anybody_looked_her_music_can_be_paused_there(world):
    controller, player = world
    await _add(player, "a")
    _moved(controller, player)

    await player.manager.pause(GUILD)

    assert (controller.paused, _played(controller)) == (True, [A])


async def test_a_song_that_ended_after_a_move_is_not_begun_again(world):
    controller, player = world
    await _add(player, "a", "b")
    _moved(controller, player)
    controller.playback = None  # it ended, and the event was lost

    await _looks(player)

    assert _played(controller) == [A, B]


@pytest.mark.parametrize("event", ["room_emptied", "connection_lost"])
@pytest.mark.parametrize("gone", [False, True])
async def test_the_end_of_a_moved_connection_ends_the_music(world, event, gone):
    """Told as it happens, or once the connection is gone, and nobody had looked since the move."""
    controller, player = world
    await _add(player, "a", "b")
    _moved(controller, player)
    run = controller.run
    if gone:
        controller.restart(connected=False)

    await player.report(event, generation=run, room=ELSEWHERE)

    assert await _now(player) == ("idle", None, [])
    await _looks(player)
    assert _played(controller) == [A]


async def test_a_new_start_after_a_move_finds_her_and_her_list_in_the_new_room(world):
    controller, player = world
    await _add(player, "a", "b")
    _moved(controller, player)

    await player.start()
    await _looks(player)

    assert await _now(player) == ("playing", "Song a", ["Song b"])
    assert (_played(controller), controller.room) == ([A], ELSEWHERE)


# The process with the player starts anew.


@pytest.mark.parametrize("controller_too", [False, True])
async def test_a_paused_song_stays_paused_when_the_process_starts_anew(world, controller_too):
    controller, player = world
    await _add(player, "a", "b")
    await _ask(player, "pause")
    if controller_too:
        controller.restart()

    await player.start()
    await _looks(player)

    assert _played(controller) == [A]
    assert await _now(player) == ("paused", "Song a", ["Song b"])
    assert await _ask(player, "resume") == "complete"
    assert _played(controller) == ([A, A] if controller_too else [A])


async def test_a_song_cut_off_while_the_process_was_away_goes_on(world):
    controller, player = world
    await _add(player, "a", "b")
    await player.stop()
    controller.restart()

    await player.start()

    assert _played(controller) == [A, A]


async def test_a_song_that_ends_while_the_process_starts_is_played_once(world):
    """The controller tells it before the process knows what it had, and is asked to tell it
    again; by then the next song plays."""
    controller, player = world
    await _add(player, "a", "b")
    ended = controller.playback
    await player.start(ready=False)
    controller.playback = None

    early = await player.report("track_finished", id="ended", playback=ended)
    await player.ready()
    again = await player.report("track_finished", id="ended", playback=ended)

    assert (early["status"], early["outcome"]) == (503, "unavailable")
    assert again["outcome"] == "complete"
    assert _played(controller) == [A, B]
    assert await _now(player) == ("playing", "Song b", [])


# The controller comes later than the process, or is away when she is to speak.


async def test_a_controller_that_comes_late_is_found_when_she_is_to_speak(world):
    controller, player = world
    assert (await _list(player))["run"] is None

    controller.room = ROOM
    controller.restart()

    told = await _list(player)
    assert (told["run"], told["room"]["id"]) == (controller.run, ROOM)
    assert await player.hub.stream_speech(GUILD, b"mp3", "audio/mpeg") is Spoken.SAID


async def test_a_reply_while_the_controller_is_away_does_not_leave_her_mute_or_the_list_stuck(
        world):
    controller, player = world
    await _add(player, "a", "b")
    controller.restart(connected=False)
    assert await player.hub.stream_speech(GUILD, b"lost", "audio/mpeg") is Spoken.NOT_SAID
    assert (await _list(player))["run"] is None

    controller.room = ROOM
    controller.restart()

    assert (await _list(player))["run"] == controller.run
    assert await player.hub.stream_speech(GUILD, b"heard", "audio/mpeg") is Spoken.SAID
    controller.finish_speech()
    await _looks(player)
    await player.report("track_finished", playback=controller.playback)
    assert _played(controller) == [A, A, B]


# Nobody knows how it ended.


async def test_a_song_with_no_known_end_is_told_so_and_keeps_its_list(world):
    """Every answer to `play` is lost, and the song plays."""
    controller, player = world
    await player.hub.join(GUILD, ROOM)
    controller.loses = 1000

    assert await _ask(player, "add", accounts=[ASKER], wanted="a") == "uncertain"
    controller.loses = 0
    await _add(player, "b")

    assert controller.room == ROOM
    assert await _now(player) == ("playing", "Song a", ["Song b"])
    await _looks(player, 1)  # the controller tells which playing it is
    await player.report("track_finished", playback=controller.playback)
    assert _played(controller) == [A, B]


async def test_going_past_a_song_with_no_known_end_neither_empties_the_list_nor_leaves(world):
    controller, player = world
    await _add(player, "a", "b", "c")
    earlier = controller.playback
    controller.loses = 1000

    assert await _ask(player, "go_past") == "uncertain"
    controller.loses = 0

    assert controller.room == ROOM
    assert await _now(player) == ("playing", "Song b", ["Song c"])
    await player.report("track_finished", playback=earlier)
    assert await _now(player) == ("playing", "Song b", ["Song c"])


async def test_a_song_that_was_found_and_could_not_be_played_is_not_told_as_not_found(world):
    controller, player = world
    await player.hub.join(GUILD, ROOM)
    controller._do = lambda _asked, does=controller._do: (
        does(_asked) if _asked.kind != "play"
        else Ended(OperationOutcome.REJECTED, "not_connected"))

    told = await player.ask({"id": "x", "kind": "add", "subject": GUILD, "room": TEXT_ROOM,
                             "accounts": [ASKER], "wanted": "a"}, NORA_CREDENTIAL)

    assert (told["outcome"], told["payload"]["reason"]) == ("rejected", "join_failed")
