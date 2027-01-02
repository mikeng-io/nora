"""A picture Nora made or fetched is found, and sent by its handle, only where everybody who will
see it is among the people of the room it names (docs/design/principles.md, 6 to 9)."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nora.access import IdentityAccess
from nora.agent.catalog.groups import NATIVE_TOOL_BUDGETS
from nora.agent.guards import Deliverer
from nora.agent.lineage import LineagePolicy
from nora.agent.room import Room
from nora.agent.tool_deps import (
    MediaDeps,
    MemoryDeps,
    ToolCollaborators,
    ToolDeps,
    TurnDeps,
)
from nora.agent.tools import build_tool_specs
from nora.doctrine.loader import DoctrineStore
from nora.domain.lineage import message
from nora.domain.media import MediaBlob, MediaObject
from nora.domain.models import ConversationTarget
from nora.memory import gathering, looked_into
from nora.obs.metrics import Metrics
from nora.persons import load_persons
from nora.policy import Conversation, Policy
from nora.testing import FakeBlobStore, FakeMediaObjectStore, FakeRecordStore, FakeRosterSource
from tests.builders import HONG_KONG
from tests.fakes import SinkSender
from tests.test_doctrine_loader import write

ANNA, BEN, CARL, DORA = "anna", "ben", "carl", "dora"
PHONES = {ANNA: "+10000000001", BEN: "+10000000002", CARL: "+10000000003", DORA: "+10000000004"}
STRANGER = "+19999999999"
FRIENDS, GAMES = "friends", "games"
#: A room by its name, and somebody's private chat by theirs.
PLACES = (FRIENDS, GAMES, ANNA, BEN, CARL)
PICTURE, OWN = "a1b2c3" + "0" * 58, "d4e5f6" + "0" * 58
CODE, OWN_CODE = PICTURE[:6], OWN[:6]


class _Lines(FakeRecordStore):
    async def append(self, *, owner_required: bool = False, **row: Any) -> int:
        return await super().append(**row)


class _PortalSender(SinkSender):
    """A private chat's way out: her line is written for a turn, and holds its files."""

    platform = "portal"
    action_owner = SimpleNamespace(kind="work", id="w-1")
    first_line = 0

    async def hold(self, conversation_id: str, files: tuple) -> tuple[MediaBlob, ...]:
        self.sent_attachments.append(tuple(files))
        return tuple(MediaBlob("f" * 64, one.media_type, len(one.content)) for one in files)


class _Unreadable(tuple):
    def __iter__(self):
        raise OSError("the rooms could not be read")


@dataclass
class World:
    tmp_path: Path
    media: FakeMediaObjectStore = field(default_factory=FakeMediaObjectStore)
    blobs: FakeBlobStore = field(default_factory=FakeBlobStore)
    people: dict[str, tuple[str, ...]] = field(
        default_factory=lambda: {FRIENDS: (ANNA, BEN, CARL), GAMES: (ANNA, BEN)})
    strangers: tuple[str, ...] = ()
    #: No member list can be read.
    lists_down: bool = False
    #: Whether the tools are told who the rooms are, and whether that can be read.
    wired: bool = True
    readable: bool = True

    def __post_init__(self) -> None:
        identity = self.tmp_path / "identity.toml"
        identity.write_text("".join(
            f'[persons.{key}]\nname = "{key.title()}"\n'
            f'[[persons.{key}.signal]]\nphone = "{phone}"\n' for key, phone in PHONES.items()))
        self.persons = load_persons(identity)
        doctrine = self.tmp_path / "doctrine"
        doctrine.mkdir()
        write(doctrine, "identity.md", name="soul", order=10, body="You are Nora.")
        self.doctrine = DoctrineStore(doctrine, canary="C", metrics=Metrics()).get()

    def hold(self, made_in: str | None, *, sha: str = PICTURE, source: str = "generated",
             at_ms: int = 1_000) -> None:
        """A picture in the library, made or fetched in `made_in`; None names no room."""
        provenance: dict[str, object] = {} if made_in is None else {
            "platform": "signal" if made_in in self.people else "portal",
            "conversation_id": made_in}
        self.media.objs[sha] = MediaObject(
            sha256=sha, media_type="image/png", size=4, source=source, description="a cat",
            provenance=provenance, created_at_ms=at_ms)
        self.blobs.blobs[sha] = sha.encode()

    def _tools(self, place: str) -> tuple[dict[str, Any], SinkSender]:
        platform = "portal" if place in PHONES else "signal"
        kind = "dm" if place in PHONES else "group"
        rooms = tuple(Conversation("signal", frozenset({key}), frozenset(names), primary_id=key,
                                   unit="unit") for key, names in self.people.items())
        policy = Policy(rooms, _by_id={("signal", r.primary_id): r for r in rooms},
                        _primary="unit")
        lineage = LineagePolicy.from_policy(
            policy, access=IdentityAccess.for_files(self.persons, policy))
        if not self.readable:
            lineage = replace(lineage, rooms=_Unreadable())
        roster = None if platform == "portal" or self.lists_down else FakeRosterSource(groups={
            key: (*(frozenset({PHONES[who]}) for who in names),
                  *(frozenset({account}) for account in self.strangers if key == place))
            for key, names in self.people.items()})
        sink = _PortalSender() if platform == "portal" else SinkSender()
        store = _Lines()
        deliverer = Deliverer(
            store=store, adapter=sink, target=ConversationTarget(platform, place, kind),
            doctrine=self.doctrine, canary="C", tag_id="t1", nora_sender_id="nora",
            message_cap=NATIVE_TOOL_BUDGETS["message_send"], audience="tag", metrics=Metrics())
        specs = build_tool_specs(deps=ToolDeps(
            zone=HONG_KONG,
            turn=TurnDeps(
                store=store, conversation_id=place, conversation_type=kind,
                persons=self.persons, deliverer=deliverer, metrics=Metrics(),
                room=Room(platform=platform, conversation_id=place, roster_source=roster,
                          persons=self.persons)),
            collaborators=ToolCollaborators(
                media=MediaDeps(media_store=self.media, blob_store=self.blobs),
                memory=MemoryDeps(lineage=lineage if self.wired else None)),
        ))
        return {spec.name: spec.call for spec in specs}, sink

    async def search(self, place: str) -> dict:
        tools, _ = self._tools(place)
        return await tools["media_search"]()

    async def found(self, place: str) -> list[str] | str:
        """The handles the library lists there, or the status that says it could not look."""
        out = await self.search(place)
        return [r["handle"] for r in out["results"]] if out["status"] == "ok" else out["status"]

    async def send(self, place: str, handle: str = CODE) -> dict:
        tools, sink = self._tools(place)
        out = await tools["message_send"](media=handle)
        went = [a.content[:6].decode() for sent in sink.sent_attachments for a in sent]
        assert went == ([handle] if out["status"] == "ok" else [])
        return out

    async def sent(self, place: str, handle: str = CODE) -> str:
        return (await self.send(place, handle))["status"]


@pytest.fixture
def world(tmp_path) -> World:
    return World(tmp_path)


@pytest.mark.parametrize("source", ["generated", "fetched"])
@pytest.mark.parametrize(("made_in", "open_to"), [
    (GAMES, {GAMES, ANNA, BEN}),
    (FRIENDS, {FRIENDS, GAMES, ANNA, BEN, CARL}),
    (ANNA, {ANNA}),
    (None, set()),
], ids=["in Games", "in Friends", "in Anna's private chat", "in no room"])
async def test_a_picture_is_found_and_sent_only_among_the_people_of_its_room(
    world, source, made_in, open_to,
) -> None:
    world.hold(made_in, source=source)
    for place in PLACES:
        if place in open_to:
            assert (await world.found(place), await world.sent(place)) == ([CODE], "ok"), place
        else:
            assert await world.found(place) == [], place
            # Closed reads exactly like a handle that nothing has.
            closed = await world.send(place)
            assert closed["status"] == "nothing_found", place
            assert closed == await world.send(place, "ffffff"), place


async def test_a_turn_that_finds_a_picture_keeps_the_room_it_was_made_in(world) -> None:
    world.hold(FRIENDS)
    with gathering(f"signal:{GAMES}"):
        assert await world.found(GAMES) == [CODE]
        assert message(f"signal:{FRIENDS}") in set(looked_into().entries())


async def test_who_leaves_a_room_loses_its_pictures_and_who_joins_gains_them(world) -> None:
    world.hold(GAMES)
    assert (await world.found(BEN), await world.found(CARL)) == ([CODE], [])
    world.people[GAMES] = (ANNA, CARL)
    assert (await world.found(BEN), await world.sent(BEN)) == ([], "nothing_found")
    assert (await world.found(CARL), await world.sent(CARL)) == ([CODE], "ok")


@pytest.mark.parametrize("who", ["a member", "a guest"])
async def test_somebody_new_in_a_room_closes_what_they_may_not_know_there(world, who) -> None:
    """Carl is not in Games, so what Friends made is shown there until somebody joins who was
    not in Friends. What Games made itself stays."""
    world.hold(FRIENDS)
    world.hold(GAMES, sha=OWN)
    assert sorted(await world.found(GAMES)) == [CODE, OWN_CODE]
    if who == "a member":
        world.people[GAMES] = (ANNA, BEN, DORA)
    else:
        world.strangers = (STRANGER,)
    assert await world.found(GAMES) == [OWN_CODE]
    assert await world.sent(GAMES) == "nothing_found"
    assert await world.sent(GAMES, OWN_CODE) == "ok"
    assert await world.found(FRIENDS) != "unavailable"


async def test_newer_closed_pictures_do_not_push_an_open_one_out(world) -> None:
    for index in range(50):
        world.hold(GAMES, sha=f"{index:06x}" + "1" * 58, at_ms=5_000 + index)
    world.hold(FRIENDS)
    assert await world.found(CARL) == [CODE]


async def test_with_member_lists_unread_the_room_keeps_its_own_and_the_rest_is_unavailable(
    world,
) -> None:
    """A picture of Friends is open in Games only if it can be told who is there."""
    world.hold(FRIENDS)
    world.lists_down = True
    assert (await world.found(GAMES), await world.sent(GAMES)) == ("unavailable", "unavailable")
    world.hold(GAMES, sha=OWN)
    out = await world.search(GAMES)
    assert [r["handle"] for r in out["results"]] == [OWN_CODE]
    assert out["results"][0]["created_at"].endswith("+08:00"), "in her zone, no bare number"
    assert "there may be more" in out["note"]
    assert await world.sent(GAMES, OWN_CODE) == "ok"


@pytest.mark.parametrize("broken", ["not wired", "rooms unread", "no listed room", "index down"])
async def test_where_nobody_can_tell_the_library_is_unavailable(world, broken) -> None:
    world.hold(GAMES)
    place = GAMES
    if broken == "not wired":
        world.wired = False
    elif broken == "rooms unread":
        world.readable = False
    elif broken == "no listed room":
        place = "elsewhere"
    else:
        world.media.fail = True
    assert (await world.found(place), await world.sent(place)) == ("unavailable", "unavailable")


class _TooWide(FakeMediaObjectStore):
    """An index that answers with rows of rooms it was not asked about."""

    async def lookup_search(self, **asked):
        return await super().lookup_search(**{**asked, "rooms": self._every_room()})

    async def lookup_prefix(self, **asked):
        return await super().lookup_prefix(**{**asked, "rooms": self._every_room()})

    def _every_room(self) -> set[str]:
        return {obj.room for obj in self.objs.values() if obj.room}


async def test_a_closed_row_the_index_returns_is_kept_back_and_reported(world, caplog) -> None:
    world.media = _TooWide()
    world.hold(GAMES)
    assert (await world.found(FRIENDS), await world.sent(FRIENDS)) == (
        "unavailable", "unavailable")
    assert "the guard kept back 1 rows" in caplog.text
    world.hold(FRIENDS, sha=OWN)
    assert await world.found(FRIENDS) == [OWN_CODE]
    assert "there may be more" in (await world.search(FRIENDS))["note"]
    assert await world.sent(FRIENDS, OWN_CODE) == "ok"
