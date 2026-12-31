"""A group's music asked for in a chat, over a real database: the change is the person's, on their
own group's list, and what is said of it is what the list then holds."""

from __future__ import annotations

from typing import Any

import pytest
import sqlalchemy as sa

from nora.domain.api import OperationAnswer, OperationOutcome
from nora.domain.ports import MusicAsker, MusicToolOutcome
from nora.memory import ActAuthority, Outcome
from nora.music.adapters.chat import GroupMusicInChat
from nora.music.app.operations import MusicOperations
from nora.music.app.reads import MusicReads
from nora.music.domain.model import NEXT_MAX
from nora.voice.adapters.tools import _music_result

from .conftest import UNIT, World, as_, op, track


class Acts:
    """Runs each act and keeps where it went, for whom, and how it was judged."""

    def __init__(self) -> None:
        self.kept: list[tuple[str, str, ActAuthority, Outcome]] = []

    async def invoke(
        self, executor: str, destination: str, event: str, authority: ActAuthority, call: Any, *,
        judge: Any,
    ) -> Any:
        value = await call()
        self.kept.append((executor, destination, authority, judge(value)))
        return value


@pytest.fixture
def acts() -> Acts:
    return Acts()


@pytest.fixture
def chat(world: World, acts: Acts) -> GroupMusicInChat:
    async def _names(_ids: frozenset[str]) -> dict[str, str]:
        return {}

    async def _canonical(person: str) -> str | None:
        return {"old-mei": "mei"}.get(person, person)

    store = world.store()
    return GroupMusicInChat(
        reads=lambda opens: MusicReads(
            store=store, opens=opens, names=_names, source=world.source),
        operations=MusicOperations(store=store, member_units=world.member_units),
        member_units=world.member_units, canonical_person=_canonical,
        effects=acts)  # type: ignore[arg-type]


def by(person: str, unit: str | None = UNIT, *, told: bool = True) -> MusicAsker:
    """`told`: whether whoever is in the chat may know what is the unit's."""

    async def _opens(_unit: str) -> bool:
        return told

    return MusicAsker(person_id=person, platform="signal", conversation_id="g1", unit=unit,
                      opens=_opens)


async def _held(world: World, unit: str = UNIT) -> Any:
    held = await world.store().held(unit)
    return held and held.music


async def _ask_for(chat: GroupMusicInChat, world: World, person: str, n: int) -> MusicToolOutcome:
    world.source.found = [track(n), track(90)]
    return await chat.play(asker=by(person), query_or_url=f"song {n}")


async def test_a_song_asked_for_goes_on_the_list_as_the_persons_own(
    world: World, chat: GroupMusicInChat, acts: Acts,
) -> None:
    first = await _ask_for(chat, world, "old-mei", 1)
    assert (first.status, first.title, first.queued) == ("ok", "Song 1", False)
    assert "on the group's list" in first.note and "Play here" in first.note
    second = await _ask_for(chat, world, "theo", 2)
    third = await _ask_for(chat, world, "mei", 3)
    assert second.queued and "number 1 " in second.note and "number 2 " in third.note
    music = await _held(world)
    assert (music.now.song.found.title, music.now.song.added_by) == ("Song 1", "mei")
    assert [(s.found.title, s.added_by) for s in music.next] == [
        ("Song 2", "theo"), ("Song 3", "mei")]
    executor, where, authority, outcome = acts.kept[0]
    assert (executor, where, outcome.verdict) == ("music.group", f"group-music:{UNIT}", "done")
    assert (authority.unit, authority.identity, authority.room) == (UNIT, "mei", "signal:g1")


async def test_what_is_on_comes_with_what_follows_and_a_place_in_it_can_be_put_next(
    world: World, chat: GroupMusicInChat,
) -> None:
    assert (await chat.status(asker=by("mei"))).status == "nothing_found"
    for n in range(1, 5):
        await _ask_for(chat, world, "mei", n)
    read = await chat.status(asker=by("theo"))
    assert (read.title, read.upcoming) == ("Song 1", ("Song 2", "Song 3", "Song 4"))
    assert (await chat.top(asker=by("theo"), position=3)).title == "Song 4"
    assert [s.found.title for s in (await _held(world)).next] == ["Song 4", "Song 2", "Song 3"]
    for nowhere in (0, 4, -1):
        moved = await chat.top(asker=by("theo"), position=nowhere)
        assert moved.status == "nothing_found", nowhere


async def test_skipping_and_turning_it_off_lose_nobodys_songs(
    world: World, chat: GroupMusicInChat,
) -> None:
    for asked in (chat.skip, chat.stop, chat.resume):
        assert (await asked(asker=by("mei"))).status == "nothing_found"
    for n in range(1, 4):
        await _ask_for(chat, world, "mei", n)
    skipped = await chat.skip(asker=by("theo"))
    assert (skipped.title, skipped.upcoming) == ("Song 1", ("Song 2", "Song 3"))
    assert "skipped" in skipped.note
    off = await chat.stop(asker=by("theo"))
    assert off.status == "ok" and "paused" in off.note
    music = await _held(world)
    assert (music.now.song.found.title, music.now.paused) == ("Song 2", True)
    assert [s.found.title for s in music.next] == ["Song 3"]
    assert (await chat.resume(asker=by("mei"))).status == "ok"
    assert not (await _held(world)).now.paused


async def _each_answer(chat: GroupMusicInChat, world: World, n: int) -> dict[str, str]:
    """What is said by everything after which somebody expects to hear a song."""
    me = by("mei")
    return {
        "add": (await _ask_for(chat, world, "mei", n)).note,
        "add more": (await _ask_for(chat, world, "mei", n + 1)).note,
        "read": (await chat.status(asker=me)).note,
        "put next": (await chat.top(asker=me, position=1)).note,
        "skip": (await chat.skip(asker=me)).note,
        "resume": (await chat.resume(asker=me)).note,
    }


async def test_it_is_said_after_each_change_whether_a_device_plays(
    world: World, chat: GroupMusicInChat, aiohttp_client: Any,
) -> None:
    for what, note in (await _each_answer(chat, world, 1)).items():
        assert "Play here" in note, what
    door = await aiohttp_client(world.door())
    await door.post("/v1/music/operations", headers=as_("theo"),
                    json=op("play_on", subject="phone-1"))
    for what, note in (await _each_answer(chat, world, 3)).items():
        assert "Play here" not in note, what
    await chat.stop(asker=by("mei"))
    assert (await chat.status(asker=by("mei"))).note == "The music is paused."
    assert (await chat.resume(asker=by("mei"))).note == ""


@pytest.mark.parametrize("paused", [False, True])
async def test_a_device_that_fell_quiet_is_not_called_playing(
    world: World, chat: GroupMusicInChat, aiohttp_client: Any, paused: bool,
) -> None:
    await _ask_for(chat, world, "mei", 1)
    door = await aiohttp_client(world.door())
    await door.post("/v1/music/operations", headers=as_("theo"),
                    json=op("play_on", subject="phone-1"))
    if paused:
        await chat.stop(asker=by("mei"))
    async with world.store()._engine.begin() as conn:
        await conn.execute(sa.text(
            "UPDATE music_lists SET heard = heard - interval '1 minute',"
            " as_of = as_of - interval '1 minute'"))
    for what, note in (await _each_answer(chat, world, 2)).items():
        assert "Play here" in note, what


async def test_the_only_song_starts_at_once_where_a_device_plays(
    world: World, chat: GroupMusicInChat, aiohttp_client: Any,
) -> None:
    door = await aiohttp_client(world.door())
    await door.post("/v1/music/operations", headers=as_("theo"),
                    json=op("play_on", subject="phone-1"))
    assert (await _ask_for(chat, world, "mei", 1)).note == "It starts now."


async def test_a_song_taken_off_meanwhile_is_not_said_to_be_next(
    world: World, chat: GroupMusicInChat, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for n in range(1, 4):
        await _ask_for(chat, world, "mei", n)
    change = chat._change

    async def _overtaken(group: Any, kind: Any, **named: Any) -> Any:
        await change(group, "remove", entry=named["entry"])
        return await change(group, kind, **named)

    monkeypatch.setattr(chat, "_change", _overtaken)
    moved = await chat.top(asker=by("mei"), position=2)
    assert (moved.status, moved.title) == ("nothing_found", None)


async def test_a_change_nobody_knows_the_end_of_is_called_neither_done_nor_failed(
    world: World, chat: GroupMusicInChat, acts: Acts, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _ask_for(chat, world, "mei", 1)
    uncertain = chat._operations._answer(OperationOutcome.UNCERTAIN, None)

    async def _unknown(*_a: Any) -> OperationAnswer[Any]:
        return uncertain

    monkeypatch.setattr(chat._operations, "apply", _unknown)
    for answer in (await _ask_for(chat, world, "mei", 2), await chat.skip(asker=by("mei"))):
        told = str(_music_result(answer)["note"])  # what Nora reads, and says to the person
        assert "not known whether" in told and "couldn't" not in told
        assert acts.kept[-1][3].verdict == "uncertain"


async def test_a_link_adds_every_song_behind_it_and_words_add_one(
    world: World, chat: GroupMusicInChat,
) -> None:
    listed = await chat.play(
        asker=by("mei"), query_or_url="https://www.youtube.com/playlist?list=PL1")
    assert listed.title == "Song 1" and "5 songs were added" in listed.note
    assert len((await _held(world)).next) == 4
    await chat.play(asker=by("mei"), query_or_url="the low tide")
    assert len((await _held(world)).next) == 5


async def test_a_link_with_more_songs_than_are_taken_is_not_called_whole(
    world: World, chat: GroupMusicInChat, monkeypatch: pytest.MonkeyPatch,
) -> None:
    world.source.found = [track(n) for n in range(1, 30)]
    link = "https://www.youtube.com/playlist?list=PL1"
    assert "The first 8 songs" in (await chat.play(asker=by("mei"), query_or_url=link)).note
    monkeypatch.setattr("nora.music.app.operations.NEXT_MAX", 9)
    assert "Only 2 of the 8" in (await chat.play(asker=by("mei"), query_or_url=link)).note


async def test_only_people_of_the_group_hear_about_or_change_its_music(
    world: World, chat: GroupMusicInChat, acts: Acts,
) -> None:
    await _ask_for(chat, world, "mei", 1)
    before, kept, searched = await _held(world), len(acts.kept), world.source.asked
    for outsider in (by("ravi", told=False), by("ravi")):
        for answer in (
            await chat.play(asker=outsider, query_or_url="x"), await chat.skip(asker=outsider),
            await chat.top(asker=outsider, position=1), await chat.stop(asker=outsider),
            await chat.resume(asker=outsider),
        ):
            assert (answer.status, answer.title, answer.upcoming) == ("unavailable", None, ())
            assert "Only people of this group" in answer.note
    heard = await chat.status(asker=by("ravi", told=False))
    assert (heard.status, heard.title, heard.upcoming) == ("unavailable", None, ())
    assert (await _held(world), len(acts.kept), world.source.asked) == (before, kept, searched)


async def test_a_change_where_the_list_is_closed_says_what_was_done_and_nothing_of_the_list(
    world: World, chat: GroupMusicInChat, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for n in range(1, 4):
        await _ask_for(chat, world, "theo", n)
    mei = by("mei", told=False)
    link = await chat.play(asker=mei, query_or_url="https://www.youtube.com/playlist?list=PL1")
    assert (link.title, link.queued) == ("Song 3", False) and "2 songs were added" in link.note
    changed = [await chat.stop(asker=mei), await chat.resume(asker=mei),
               await chat.top(asker=mei, position=2), await chat.skip(asker=mei)]
    assert [(a.status, a.title, a.upcoming) for a in changed] == [("ok", None, ())] * 4
    music = await _held(world)
    assert [s.found.title for s in (music.now.song, *music.next)] == [
        "Song 3", "Song 2", "Song 3", "Song 90"]
    monkeypatch.setattr("nora.music.app.operations.NEXT_MAX", 1)
    for full in (await chat.play(asker=mei, query_or_url="x"),
                 await chat.top(asker=mei, position=50)):
        assert full.title is None and "Nothing was changed" in full.note
    assert (await chat.status(asker=mei)).status == "unavailable"


async def test_a_chat_without_a_unit_stands_for_the_only_one_and_never_for_one_of_several(
    world: World, chat: GroupMusicInChat,
) -> None:
    assert (await chat.play(asker=by("mei", None), query_or_url="x")).status == "ok"
    world.members["mei"].add("other")
    before = await _held(world)
    several = await chat.skip(asker=by("mei", None))
    assert several.status == "unavailable" and "group's own chat" in several.note
    world.members["mei"].clear()
    assert (await chat.skip(asker=by("mei", None))).status == "unavailable"
    assert (await _held(world), await _held(world, "other")) == (before, None)


async def test_what_cannot_be_added_is_said_and_never_called_done(
    world: World, chat: GroupMusicInChat, acts: Acts, monkeypatch: pytest.MonkeyPatch,
) -> None:
    world.source.found = []
    nothing = await chat.play(asker=by("mei"), query_or_url="x")
    assert nothing.status == "unavailable" and "did not answer" in nothing.note

    async def _away(*_a: Any) -> Any:
        raise RuntimeError("away")

    monkeypatch.setattr(world.source, "find", _away)
    assert (await chat.play(asker=by("mei"), query_or_url="x")).status == "unavailable"
    assert acts.kept == []
    monkeypatch.undo()
    monkeypatch.setattr("nora.music.app.operations.NEXT_MAX", 1)
    await _ask_for(chat, world, "mei", 1)
    await _ask_for(chat, world, "mei", 2)
    full = await _ask_for(chat, world, "mei", 3)
    assert full.status == "unavailable" and str(NEXT_MAX) in full.note
    assert acts.kept[-1][3].verdict == "failed"
