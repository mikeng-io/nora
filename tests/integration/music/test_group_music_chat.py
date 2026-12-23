"""A group's music asked for in a chat, over a real database: the change is the person's, on their
own group's list, and what is said of it is what the list then holds."""

from __future__ import annotations

from typing import Any

import pytest

from nora.domain.ports import MusicAsker, MusicToolOutcome
from nora.memory import ActAuthority, Outcome
from nora.music.adapters.chat import GroupMusicInChat
from nora.music.app.operations import MusicOperations
from nora.music.app.reads import MusicReads
from nora.music.domain.model import NEXT_MAX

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
        reads=MusicReads(store=store, member_units=world.member_units, names=_names,
                         source=world.source),
        operations=MusicOperations(store=store, member_units=world.member_units),
        member_units=world.member_units, canonical_person=_canonical,
        effects=acts)  # type: ignore[arg-type]


def by(person: str, unit: str | None = UNIT) -> MusicAsker:
    return MusicAsker(person_id=person, platform="signal", conversation_id="g1", unit=unit)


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
    assert (await chat.skip(asker=by("theo"))).title == "Song 1"
    off = await chat.stop(asker=by("theo"))
    assert off.status == "ok" and "paused" in off.note
    music = await _held(world)
    assert (music.now.song.found.title, music.now.paused) == ("Song 2", True)
    assert [s.found.title for s in music.next] == ["Song 3"]
    assert (await chat.resume(asker=by("mei"))).status == "ok"
    assert not (await _held(world)).now.paused


async def test_it_is_said_whether_a_device_plays(
    world: World, chat: GroupMusicInChat, aiohttp_client: Any,
) -> None:
    await _ask_for(chat, world, "mei", 1)
    for silent in (await chat.status(asker=by("mei")), await chat.resume(asker=by("mei"))):
        assert "Play here" in silent.note
    door = await aiohttp_client(world.door())
    await door.post("/v1/music/operations", headers=as_("theo"),
                    json=op("play_on", device="phone-1"))
    assert (await chat.status(asker=by("mei"))).note == ""
    assert "Play here" not in (await _ask_for(chat, world, "mei", 2)).note
    await chat.stop(asker=by("mei"))
    assert "paused" in (await chat.status(asker=by("mei"))).note
    assert (await chat.resume(asker=by("mei"))).note == ""


async def test_a_link_adds_every_song_behind_it_and_words_add_one(
    world: World, chat: GroupMusicInChat,
) -> None:
    listed = await chat.play(
        asker=by("mei"), query_or_url="https://www.youtube.com/playlist?list=PL1")
    assert listed.title == "Song 1" and "5 songs" in listed.note
    assert len((await _held(world)).next) == 4
    await chat.play(asker=by("mei"), query_or_url="the low tide")
    assert len((await _held(world)).next) == 5


async def test_only_people_of_the_group_hear_about_or_change_its_music(
    world: World, chat: GroupMusicInChat, acts: Acts,
) -> None:
    await _ask_for(chat, world, "mei", 1)
    before, kept, searched = await _held(world), len(acts.kept), world.source.asked
    outsider = by("ravi")
    for answer in (
        await chat.play(asker=outsider, query_or_url="x"), await chat.skip(asker=outsider),
        await chat.top(asker=outsider, position=1), await chat.stop(asker=outsider),
        await chat.resume(asker=outsider), await chat.status(asker=outsider),
    ):
        assert (answer.status, answer.title, answer.upcoming) == ("unavailable", None, ())
        assert "Only people of this group" in answer.note
    assert (await _held(world), len(acts.kept), world.source.asked) == (before, kept, searched)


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
    assert (await chat.play(asker=by("mei"), query_or_url="x")).status == "nothing_found"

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
