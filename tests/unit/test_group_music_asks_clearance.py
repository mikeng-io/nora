"""A group's music, asked for in a chat, is the unit's: it is told of where Clearance opens that to
whoever is there, and rests on who chose the songs. Its people change it whoever is there."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from nora.domain.api import OperationOutcome
from nora.domain.lineage import PLAY, Lineage, LineageEntry, message
from nora.domain.ports import MusicBridges, MusicToolOutcome
from nora.memory import looked_up
from nora.music.adapters.chat import GroupMusicInChat
from nora.music.app.operations import Ask
from nora.music.app.reads import MusicReads
from nora.music.domain.model import FoundTrack, Held, StoredSong
from nora.music.domain.rules import Found, GroupMusic, Song, Sounding
from tests.unit.test_before_sending import ANNA, BEN, DORA, FRIENDS, GAMES, G, _pass
from tests.unit.test_tools_ask_clearance import NOW, Tools
from tests.unit.test_tools_say_their_sources import _noted

#: Each kind of change, what the list then holds, and what is said of it where the list is closed.
CHANGES: dict[str, tuple[str, dict[str, Any], tuple[list[str], bool], str]] = {
    "add": ("music_play", {"query": "low tide"}, (["1", "2", "3", "9"], False), "was added"),
    "skip": ("music_cancel", {"scope": "track"}, (["2", "3"], False), "was skipped"),
    "pause": ("music_cancel", {"scope": "queue"}, (["1", "2", "3"], True), "is paused"),
    "resume": ("music_update", {"paused": False}, (["1", "2", "3"], False), "goes on"),
    "put next": ("music_update", {"position": 2}, (["1", "3", "2"], False), "comes next now"),
}


def _song(name: str, by: str | None) -> Song:
    return Song(name, Found(name, f"Song {name}", None, 200), by)


def _on(now: Song, *following: Song, before: tuple[Song, ...] = ()) -> GroupMusic:
    return GroupMusic(now=Sounding(now, 0.0, datetime(2026, 1, 1, tzinfo=UTC)), next=following,
                      before=before)


class Music(Tools):
    """The tools with a group's list behind them that follows its own rules, asked by Anna."""

    def __init__(self, music: GroupMusic | None = None, **world: Any) -> None:
        super().__init__(**world)
        self.asks = ANNA
        self.list = music or _on(_song("1", ANNA), _song("2", BEN), _song("3", ANNA))
        found = StoredSong("9", "unit", "somewhere", "Song 9", None, 200)
        source = SimpleNamespace(
            find=AsyncMock(return_value=[FoundTrack("somewhere", "Song 9", None, 200)]))
        store = SimpleNamespace(held=self._held, remember=AsyncMock(return_value=(found,)))

        async def _names(_ids: frozenset[str]) -> dict[str, str]:
            return {}

        async def _canonical(person: str) -> str:
            return person

        async def _invoke(*asked: Any, **_: Any) -> Any:
            return await asked[4]()

        self.music = MusicBridges(group=GroupMusicInChat(
            reads=lambda opens: MusicReads(
                store=store, opens=opens, names=_names, source=source),  # type: ignore[arg-type]
            operations=SimpleNamespace(apply=self._apply),  # type: ignore[arg-type]
            member_units=self.access.member_units, canonical_person=_canonical,
            effects=SimpleNamespace(invoke=_invoke)))  # type: ignore[arg-type]

    async def _held(self, _unit: str) -> Held:
        return Held(self.list)

    async def _apply(self, person: str, ask: Ask) -> Any:
        song = _song(ask.song or "", person)
        self.list = {
            "add": lambda: self.list.add(song, NOW), "pause": lambda: self.list.pause(NOW),
            "go_past": lambda: self.list.go_past(ask.entry or "", NOW),
            "resume": lambda: self.list.resume(NOW),
            "put_next": lambda: self.list.put_next(ask.entry or "")}[ask.kind]()
        return SimpleNamespace(outcome=OperationOutcome.COMPLETE, observed_at=NOW,
                               payload=SimpleNamespace(held=Held(self.list), record=None))

    async def reads(self, place: str) -> dict[str, Any]:
        return await self.ask(place, "music_read")

    def on_the_list(self) -> tuple[list[str], bool]:
        now = self.list.now
        return ([song.id for song in ((now.song,) if now else ()) + self.list.next],
                now is not None and now.paused)


async def test_the_groups_music_is_told_in_its_groups_and_in_the_private_chats_of_its_people(
) -> None:
    world = Music()
    for place in (FRIENDS, GAMES, ANNA):
        told = await world.reads(place)
        assert (told["status"], told["title"], told["next"]) == (
            "ok", "Song 1", ["Song 2", "Song 3"]), place


def _guest(world: Music) -> None:
    world.joins(DORA, GAMES)


def _somebody_unknown(world: Music) -> None:
    world.joins("an account of nobody", GAMES)


def _nobody_can_tell(world: Music) -> None:
    world.roster.fail = True


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("closed_by", [_guest, _somebody_unknown, _nobody_can_tell])
async def test_a_change_is_made_whoever_is_there_and_tells_only_what_was_asked(
    change, closed_by,
) -> None:
    tool, asked, then, said = CHANGES[change]
    world = Music()
    closed_by(world)
    answer = await world.ask(GAMES, tool, **asked)
    assert world.on_the_list() == then
    assert (answer["status"], answer.get("title")) == (
        "ok", "Song 9" if change == "add" else None)
    assert said in answer["note"] and set(answer) <= {"status", "title", "note"}
    assert not any(f"Song {n}" in str(answer) for n in (1, 2, 3))
    assert "number" not in answer["note"] and "No device" not in answer["note"]


@pytest.mark.parametrize("change", CHANGES)
async def test_a_change_is_told_whole_where_everybody_is_of_the_unit(change) -> None:
    tool, asked, then, _ = CHANGES[change]
    world = Music()
    answer = await world.ask(GAMES, tool, **asked)
    assert world.on_the_list() == then
    assert (answer["status"], answer["title"], answer.get("next"), answer.get("queued")) == {
        "add": ("ok", "Song 9", None, True), "skip": ("ok", "Song 1", ["Song 2", "Song 3"], None),
        "pause": ("ok", "Song 1", None, None), "resume": ("ok", "Song 1", None, None),
        "put next": ("ok", "Song 3", None, None)}[change]


@pytest.mark.parametrize("change", ["skip", "pause", "resume", "put next"])
async def test_why_nothing_was_changed_is_told_only_where_the_list_is(change) -> None:
    tool, asked, _, _ = CHANGES[change]
    world = Music(GroupMusic())
    whole = await world.ask(GAMES, tool, **asked)
    assert "list" in whole["note"] or "waits" in whole["note"]
    _guest(world)
    answer = await world.ask(GAMES, tool, **asked)
    assert answer["status"] == whole["status"] == "nothing_found"
    assert "Nothing was changed" in answer["note"] and "list" not in answer["note"]


@pytest.mark.parametrize("change", CHANGES)
async def test_who_is_not_of_the_unit_changes_nothing(change) -> None:
    tool, asked, _, _ = CHANGES[change]
    world = Music()
    world.asks, before = DORA, world.list
    _guest(world)
    answer = await world.ask(GAMES, tool, **asked)
    assert answer["status"] == "unavailable" and "Song" not in str(answer)
    assert "Only people of this group" in answer["note"] and world.list == before


@pytest.mark.parametrize("guest", [DORA, "an account of nobody"])
async def test_while_a_guest_is_there_the_list_is_not_told(guest) -> None:
    world = Music()
    world.joins(guest, GAMES)
    answer = await world.reads(GAMES)
    assert answer["status"] == "unavailable" and "Song" not in str(answer)
    assert "everybody is one of its people" in answer["note"]
    assert (await world.reads(FRIENDS))["status"] == "ok", "a guest closes one room alone"
    world.leaves(guest, GAMES)
    assert (await world.reads(GAMES))["status"] == "ok"


async def test_a_list_of_people_that_was_not_read_is_no_answer_about_the_music() -> None:
    world = Music()
    world.roster.fail = True
    answer = await world.reads(GAMES)
    assert answer["status"] == "unavailable" and "can't be reached" in answer["note"]
    assert (await world.reads(ANNA))["status"] == "ok"


@pytest.mark.parametrize("change", CHANGES)
async def test_what_a_change_tells_of_the_list_rests_on_who_chose_it(change) -> None:
    tool, asked, _, _ = CHANGES[change]
    world = Music(_on(_song("1", ANNA), _song("2", BEN), _song("3", BEN)))
    _, entries, untold = await _noted(world.at(GAMES)[tool], **asked)
    assert ({LineageEntry(PLAY, ANNA), LineageEntry(PLAY, BEN)} <= entries, untold) == (True, False)
    _guest(world)
    _, entries, untold = await _noted(world.at(GAMES)[tool], **asked)
    assert (entries, untold) == ({message(G)}, False)


async def test_a_chat_of_one_unit_tells_nothing_of_the_music_of_another() -> None:
    world = Music()
    world.unit = "another"
    answer = await world.reads(GAMES)
    assert answer["status"] == "unavailable" and "Song" not in str(answer)


async def test_somebody_who_left_every_group_hears_of_it_no_more() -> None:
    world = Music(people={FRIENDS: {BEN}, GAMES: {BEN}})
    assert (await world.reads(ANNA))["status"] == "unavailable"


@pytest.mark.parametrize(("music", "whose"), [
    (_on(_song("1", ANNA), _song("2", BEN)), {ANNA, BEN}),
    (_on(_song("1", ANNA), _song("2", None)), {ANNA}),
    (_on(_song("3", None), before=(_song("2", BEN), _song("1", ANNA))), {BEN}),
    (_on(_song("3", ANNA), before=(_song("2", BEN),)), {ANNA}),
])
async def test_what_is_told_of_the_music_rests_on_who_chose_it(music, whose) -> None:
    answer, entries, untold = await _noted(Music(music).at(GAMES)["music_read"])
    assert answer["status"] == "ok"
    assert (entries, untold) == (
        {message(G), *(LineageEntry(PLAY, person) for person in whose)}, False)


async def test_a_song_of_which_nobody_can_say_who_chose_it_is_not_known_to_be_from_anybody(
) -> None:
    _, _, untold = await _noted(Music(_on(_song("1", None))).at(GAMES)["music_read"])
    assert untold


async def test_what_plays_is_passed_on_only_where_everybody_may_know_it() -> None:
    world = Music()

    async def goes() -> str:
        with _pass():
            assert (await world.reads(GAMES))["status"] == "ok"
            found = looked_up({G})
            assert isinstance(found, Lineage)
            return str(await world.sending.there("signal", FRIENDS, found))

    assert await goes() == "open"
    world.joins(DORA, FRIENDS)
    assert await goes() == "closed"


async def test_what_plays_in_a_voice_room_is_that_rooms_alone() -> None:
    class _Player:
        async def status(self, **_: Any) -> MusicToolOutcome:
            return MusicToolOutcome(status="ok", title="Song 1")

    world = Music()
    world.music = MusicBridges(voice=_Player())  # type: ignore[arg-type]
    world.platform = "discord"
    answer, entries, untold = await _noted(world.at(GAMES)["music_read"])
    assert answer["status"] == "ok"
    assert (entries, untold) == ({message(f"discord:{GAMES}")}, False)
