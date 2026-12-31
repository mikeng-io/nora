"""A group's music, asked for in a chat, is the unit's: it is told and changed where Clearance opens
that to whoever is there, and it rests on who chose the songs."""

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
from nora.music.app.reads import MusicReads
from nora.music.domain.model import Held
from nora.music.domain.rules import Found, GroupMusic, Song, Sounding
from tests.unit.test_before_sending import ANNA, BEN, DORA, FRIENDS, GAMES, G, _pass
from tests.unit.test_tools_ask_clearance import Tools
from tests.unit.test_tools_say_their_sources import _noted

EVERY_WAY: dict[str, tuple[str, dict[str, Any]]] = {
    "read": ("music_read", {}), "add": ("music_play", {"query": "low tide"}),
    "skip": ("music_cancel", {"scope": "track"}), "pause": ("music_cancel", {"scope": "queue"}),
    "resume": ("music_update", {"paused": False}), "put next": ("music_update", {"position": 1}),
}


def _song(name: str, by: str | None) -> Song:
    return Song(name, Found(name, f"Song {name}", None, 200), by)


def _on(now: Song, *following: Song, before: tuple[Song, ...] = ()) -> GroupMusic:
    return GroupMusic(now=Sounding(now, 0.0, datetime(2026, 1, 1, tzinfo=UTC)), next=following,
                      before=before)


class Music(Tools):
    """The tools with a group's list behind them, asked by Anna."""

    def __init__(self, music: GroupMusic | None = None, **world: Any) -> None:
        super().__init__(**world)
        self.asks = ANNA
        self.source = SimpleNamespace(find=AsyncMock(return_value=[]))
        self.applied = AsyncMock(return_value=SimpleNamespace(
            outcome=OperationOutcome.UNCERTAIN, payload=None))
        store = SimpleNamespace(held=AsyncMock(
            return_value=Held(music or _on(_song("1", ANNA), _song("2", BEN)))),
            remember=AsyncMock(return_value=()))

        async def _names(_ids: frozenset[str]) -> dict[str, str]:
            return {}

        async def _canonical(person: str) -> str:
            return person

        async def _invoke(*asked: Any, **_: Any) -> Any:
            return await asked[4]()

        self.music = MusicBridges(group=GroupMusicInChat(
            reads=lambda opens: MusicReads(
                store=store, opens=opens, names=_names, source=self.source),  # type: ignore[arg-type]
            operations=SimpleNamespace(apply=self.applied),  # type: ignore[arg-type]
            member_units=self.access.member_units, canonical_person=_canonical,
            effects=SimpleNamespace(invoke=_invoke)))  # type: ignore[arg-type]

    async def reads(self, place: str) -> dict[str, Any]:
        return await self.ask(place, "music_read")


async def test_the_groups_music_is_told_in_its_groups_and_in_the_private_chats_of_its_people(
) -> None:
    world = Music()
    for place in (FRIENDS, GAMES, ANNA):
        told = await world.reads(place)
        assert (told["status"], told["title"], told["next"]) == ("ok", "Song 1", ["Song 2"]), place


@pytest.mark.parametrize("way", EVERY_WAY)
@pytest.mark.parametrize("guest", [DORA, "an account of nobody"])
async def test_while_a_guest_is_there_it_is_neither_told_nor_changed(way, guest) -> None:
    tool, asked = EVERY_WAY[way]
    world = Music()
    world.joins(guest, GAMES)
    answer = await world.ask(GAMES, tool, **asked)
    assert answer["status"] == "unavailable" and "Song" not in str(answer)
    assert "everybody is one of its people" in answer["note"]
    assert not world.applied.called and not world.source.find.called
    assert (await world.reads(FRIENDS))["status"] == "ok", "a guest closes one room alone"
    world.leaves(guest, GAMES)
    await world.ask(GAMES, tool, **asked)
    assert (await world.reads(GAMES))["status"] == "ok"
    assert world.applied.called or world.source.find.called or way == "read"


async def test_a_list_of_people_that_was_not_read_is_no_answer_about_the_music() -> None:
    world = Music()
    world.roster.fail = True
    answer = await world.reads(GAMES)
    assert answer["status"] == "unavailable" and "can't be reached" in answer["note"]
    assert (await world.reads(ANNA))["status"] == "ok"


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
