"""One table of cases on the real stores, asked of the pages that show files, whereabouts, places,
music and people, and of the same person's private chat with Nora. Alice, Bob and Carol are Anna,
Ben and Carl of docs/design/principles.md: all three are in Friends, where location is on, and
Alice and Bob alone are in Games."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass, field, replace
from datetime import timedelta
from hashlib import sha256
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.clearance import Readers
from nora.agent.lineage import LineagePolicy
from nora.agent.own_pages import OwnPages, for_outside
from nora.agent.whereis import resolvable_places
from nora.computer.app.export_reads import ExportReads
from nora.conversation import LineFileReads
from nora.domain.access_contract import ANYONE, Action, Effect, Identity, Statement, authored
from nora.domain.api import ReadOutcome
from nora.domain.computer_exports import ComputerExport
from nora.domain.computer_rooms import open_work, work_rooms
from nora.domain.lineage import PORTAL, ROW, Lineage, LiveRoom, message
from nora.domain.managed import SourceObservation, check_unavailable, room_scope_id
from nora.domain.management import Scope, ScopeKind
from nora.domain.presence import WireState
from nora.domain.presence_circles import CircleUnavailableError, NoCircleSourceError
from nora.domain.resource_registry import room_address, unit_address
from nora.infra.sql.computer_exports import SqlComputerExportStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_registration import serve_every_unit
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.location import DaySources
from nora.location import wire as location_wire
from nora.location.adapters.place_store import SqlPlaceStore
from nora.location.domain.saved_places import PlaceAsk
from nora.media import wire as media_wire
from nora.media.adapters.sent_media_store import SqlSentMedia
from nora.media.app.gallery import LookedPosts
from nora.media.app.whole_gallery import WholeGallery
from nora.memory import GraphReadBudget, GraphReadTime
from nora.memory.domain.retrieval import ReadingRoom
from nora.memory.wire import SqlPastDays, graph_query_engine
from nora.music import wire as music_wire
from nora.music.domain.model import FoundTrack
from nora.people import PeopleInReach
from nora.people.app.presence_identity import ManagedPresenceAccounts
from nora.people.domain.people_in_reach import KnownPerson, ListedPeople
from nora.persons import Persons
from nora.policy import Policy
from tests.builders import HONG_KONG
from tests.infra.test_retrieval_scope import Scenario
from tests.web.own_pages import own_chat_tools, own_lineage
from tests.web.past_days_world import NOW, ROOM, ROOM_SCOPE, UNIT, World, build_world, hour

pytestmark = pytest.mark.integration

ALICE, BOB, CAROL = PEOPLE = "alice", "bob", "carol"
ALL, OF_GAMES, NOBODY = frozenset(PEOPLE), frozenset({ALICE, BOB}), frozenset[str]()
GAMES, PLAZA = ("signal", "room-games"), ("signal", "room-plaza")
F, G, CHAT = ":".join(ROOM), ":".join(GAMES), f"{PORTAL}:{ALICE}"
A_MOMENT_AGO = NOW - timedelta(minutes=4)
BUDGET = GraphReadBudget(
    anchors=200, candidates=200, edges=200, rows=200, seconds=30)
_KINDS = {"pdf": "application/pdf", "jpg": "image/jpeg"}


def _on(*rooms: str) -> Any:
    return Lineage.of({ROW: tuple(map(message, rooms))}).to_json()


#: What came with a message, by the file's name: how the message is written.
FILES: dict[str, dict[str, Any]] = {
    f"{key}.{ending}": planes for ending in _KINDS for key, planes in {
        "sent-in-friends": {"room": ROOM[1], "origin_room": F},
        "sent-in-games": {"room": GAMES[1], "origin_room": G},
        "sent-in-friends-from-games": {
            "room": ROOM[1], "origin_room": F, "lineage": _on(F, G)},
        "sent-in-alices-chat": {
            "room": ALICE, "origin_room": CHAT, "platform": PORTAL, "dm": True,
            "direct_owner": ALICE},
    }.items()}


#: The files of Nora's computer, by title: the room she sent each in.
MADE = {"made-in-friends": ROOM, "made-in-games": GAMES, "made-in-alices-chat": (PORTAL, ALICE)}


def _item(name: str) -> str:
    """What a message is registered under."""
    return f"item:{sha256(name.encode()).hexdigest()}"


def _files(name: str, who: Iterable[str]) -> dict[str, frozenset[str]]:
    return {f"{name}.{ending}": frozenset(who) for ending in _KINDS}


def _where(**told: Iterable[str]) -> dict[str, frozenset[str]]:
    """To whom it is told where each is now and was on the past day."""
    return {f"where {one} {when}": frozenset(who) for one, who in told.items()
            for when in ("is", "was")}


#: By record, who may know it while everything is as the module says.
AS_IT_IS: dict[str, frozenset[str]] = {
    **_files("sent-in-friends", ALL), **_files("sent-in-games", OF_GAMES),
    **_files("sent-in-friends-from-games", OF_GAMES), **_files("sent-in-alices-chat", {ALICE}),
    **_where(alice=ALL, bob=ALL, carol=ALL),
    "place of the unit": ALL, "place of the circle": ALL, "song": ALL,
    "people of friends": ALL, "people of games": OF_GAMES,
    "made-in-friends": ALL, "made-in-games": OF_GAMES, "made-in-alices-chat": frozenset({ALICE}),
}


class _Listed:
    """Who is on each list, as the lists themselves say."""

    def __init__(self, bindings: Any) -> None:
        self._bindings = bindings

    async def listed(self, _viewer: str, rooms: Any) -> ListedPeople:
        lists = {scope: frozenset(row.person_id for row in rows)
                 for scope, rows in (await self._bindings.rosters_of(rooms)).items()}
        return ListedPeople({one: KnownPerson(one, one.title()) for one in PEOPLE}, lists)


@dataclass
class Shown:
    """The pages of everybody, and their chats, over one world."""

    world: World
    circles_down: bool = False
    circles_read_since: bool = False
    pages_circles_fail: CircleUnavailableError | None = None
    unlisted: frozenset[str] = frozenset()
    files: set[str] = field(default_factory=set)

    async def sent(self, name: str, planes: dict[str, Any]) -> None:
        """A message of Alice's that carries one file of this name."""
        self.files.add(name)
        await Scenario(self.world.engine, Persons({}, {}), Policy(())).item(
            _item(name), f"[{name}]", unit=UNIT, person=ALICE, at=NOW - timedelta(hours=1),
            exposure="external", delivery_status="sent", raw_json="{}", media_json=json.dumps([{
                "sha256": sha256(name.encode()).hexdigest(), "size": 9, "filename": name,
                "media_type": _KINDS[name.rpartition(".")[2]]}]),
            **{"lineage": _on(planes["origin_room"]), **planes})

    async def circles(self) -> dict[str, frozenset[str]]:
        if self.circles_down:
            raise RuntimeError("nobody can say who shares")
        return dict(self.world.circles)

    async def current_circles(self) -> dict[str, frozenset[str]]:
        """What the pages ask for themselves, after their clearance."""
        if self.pages_circles_fail is not None:
            raise self.pages_circles_fail
        return dict(self.world.circles) if self.circles_read_since else await self.circles()

    @property
    def lineage(self) -> LineagePolicy:
        w = self.world
        return replace(own_lineage(
            w.bindings, w.authority, w.topology, circles=self.circles, chats_in=UNIT,
            rooms=lambda: [(room, UNIT, room in w.loc_units) for room in (ROOM, *w.other_rooms)]),
            unlisted_units=lambda: self.unlisted)

    @property
    def pages(self) -> OwnPages:
        return OwnPages(self.lineage._access, self.lineage)

    def map(self) -> Any:
        return location_wire.map_reads(
            DaySources(episodes=SqlPastDays(self.world.engine), timezone="Asia/Hong_Kong",
                       kept=timedelta(days=30), poll_gap_ms=900_000, together_radius_m=150.0,
                       together_min_ms=600_000),
            store=self.world.presence, bindings=self.world.bindings, clearances=self.pages,
            current_circles=self.current_circles, clock=lambda: NOW)

    def _files_of(self) -> dict[str, Any]:
        access = self.lineage._access

        async def nobody(_ids: Any) -> dict[str, Any]:
            return {}

        return {
            "clearances": self.pages, "people": nobody,
            "line_keys": LineFileReads(
                access=access, primary_unit=lambda: UNIT,
                rows=SqlTranscriptHistory(self.world.engine), screen=lambda _: None,
                blobs=None).keys,
            "primary_room": lambda _platform, room: room, "room_label": lambda _p, room: room}

    def gallery(self) -> WholeGallery:
        async def none(*_: Any, **__: Any) -> LookedPosts:
            return LookedPosts((), None, True)

        posts: Any = SimpleNamespace(looked=none)
        return WholeGallery(posts=posts, store=SqlSentMedia(self.world.engine),
                            authority=media_wire.room_authority(**self._files_of()),
                            screen=lambda _: None)

    def attachments(self) -> Any:
        return media_wire.attachments(
            self.world.engine, screen=lambda _: None, blobs=None, **self._files_of())

    def music(self) -> Any:
        none: Any = None

        async def names(_: frozenset[str]) -> dict[str, str]:
            return {}

        return music_wire.door(
            self.world.engine, member_units=self.lineage._access.member_units,
            clearances=self.pages, names=names, blobs=None, session=none, run=none).reads

    def saved(self) -> Any:
        return location_wire.door_places(
            self.world.engine, positions=self.world.presence, bindings=self.world.bindings,
            member_units=self.lineage._access.member_units, clearances=self.pages,
            current_circles=self.current_circles,
            location_unit=lambda *room: self.world.loc_units.get(room), tz_name=HONG_KONG.key).reads

    def made(self) -> ExportReads:
        return ExportReads(store=SqlComputerExportStore(self.world.engine), clearances=self.pages,
                           primary_room=lambda _platform, room: room)

    def reach(self) -> PeopleInReach:
        return PeopleInReach(
            topology=self.world.topology, authority=self.world.authority,
            reads=_Listed(self.world.bindings), room_label=lambda _platform, room: room)

    async def page(self, who: str) -> set[str]:
        """The records on the pages of one person."""
        shown: set[str] = set()
        for reads in (self.gallery().list_media, self.attachments().list_files):
            read = await reads(who, unit=UNIT, limit=50)
            if read.outcome is not ReadOutcome.NOTHING_FOUND:  # Of no unit there is no page.
                shown |= {name for one in _whole(read)
                          if (name := (one.medium.file if hasattr(one, "medium")
                                       else one.file).name)}
        here, reads = await self.map().positions.list_positions(who), self.map().days
        shown |= {f"where {one.person_id} is" for one in _whole(here) if one.position}
        shown |= {f"where {one.person.person_id} was" for one in _whole(await reads.stays(
            who, since=hour(0), until=hour(24), person=None, cursor=None, limit=50))}
        shown |= {one.export.title for one in _whole(await self.made().list_exports(who))}
        shown |= {one.name for one in _whole(await self.saved().list(who, cursor=None, limit=50))}
        async with self.world.engine.connect() as conn:
            song = str(await conn.scalar(sa.text("SELECT id FROM music_songs")))
        read = await self.music().song(who, song)
        shown |= {"song"} if read.outcome is ReadOutcome.OK else set()
        seen = await self.reach().seen_by(who)
        assert seen is not None
        return shown | {f"people of {name}" for name, room in (("friends", ROOM), ("games", GAMES))
                        if room[1] in seen.rooms.values()}

    async def chat(self, who: str) -> set[str]:
        """The records Nora may tell in the private chat of one person."""
        lineage, access = self.lineage, self.lineage._access
        _, clearance = await Readers(access, lineage).clearance_for(
            PORTAL, who, LiveRoom(frozenset({who})))
        engine = graph_query_engine(self.world.engine, access, lineage, zone=HONG_KONG)
        async with engine.open_audience(
                ReadingRoom(PORTAL, who, LiveRoom(frozenset({who}))), frozenset(),
                GraphReadTime(NOW), BUDGET) as read:
            opened = await read.open_rows(tuple(map(_item, self.files)))
        assert opened.status == "ok", opened
        rows = {row.graph_id for row in opened.values}
        told = {name for name in self.files if _item(name) in rows}
        reads = self.map()
        tools = own_chat_tools(lineage, who, presence=self.world.presence, map_reads=reads,
                               circles=(), clock=lambda: NOW)
        for one in PEOPLE:
            now = await tools["location_read"](person=one.title())
            then = await tools["location_query"](what="day", name=one.title(), date="2026-12-18")
            told |= {f"where {one} is"} if "recorded_iso" in now else set()
            told |= {f"where {one} was"} if then.get("stays") else set()
        circles = tuple(SimpleNamespace(circle_id=key, person_ids=people)
                        for key, people in (await self.circles()).items())
        told |= {place.name for place in await resolvable_places(
            clearance=clearance, circles=circles, presence=self.world.presence, unit=UNIT) or ()}
        if clearance.permits(None, origin=None, source="presence_places"):
            told |= {"place of the unit"}
        work = open_work(clearance, own="", unit="")
        told |= {title for title, (platform, room) in MADE.items() if work is not None
                 and work.permits(work_rooms(platform, room, "tag"), source="computer_exports")}
        told |= {"song"} if UNIT in await access.member_units(who) else set()
        return told | {f"people of {name}" for name, room in (("friends", F), ("games", G))
                       if room in clearance.rooms}


def _whole(read: Any) -> tuple[Any, ...]:
    assert read.outcome is ReadOutcome.OK, read
    return tuple(read.payload.items)


async def _may(world: World, who: Iterable[str]) -> None:
    """Who may talk with Nora in private."""
    await world.statements.change(operation_id=str(uuid4()), add=[Statement(
        Identity(one), Action.DIRECT, unit_address(UNIT), Effect.ALLOW, authored())
        for one in who])


async def _put(shown: Shown, room: tuple[str, str], *who: str) -> None:
    """From now on these alone are in a room."""
    scope = Scope(ScopeKind.ROOM, room_scope_id(*room))
    for one in PEOPLE:
        await shown.world.bindings.set_membership(
            person_id=one, scope=scope, member=one in who, source="authored")
    await shown.world.may_view(*who, room=room)


@pytest.fixture
async def shown(clean_pg_url: str) -> AsyncIterator[Shown]:
    engine = serve_every_unit(create_sql_engine(clean_pg_url))
    try:
        world = await build_world(engine)
        await world.opened(GAMES, ALICE, BOB, location=False)
        world.topology.primary_unit = UNIT
        await _may(world, PEOPLE)
        made = Shown(world)
        for name, planes in FILES.items():
            await made.sent(name, planes)
        for one in PEOPLE:
            await world.stay(one, hour(1), hour(9))
            await world.fixes(one, A_MOMENT_AGO, A_MOMENT_AGO)
        await SqlPlaceStore(engine, tz_name=HONG_KONG.key).save(ALICE, PlaceAsk(
            id=str(uuid4()), kind="save_place", unit=UNIT, name="place of the unit",
            lat=1.0, lng=2.0))
        for title, (platform, room) in MADE.items():
            await SqlComputerExportStore(engine).record(ComputerExport(
                id=uuid4(), created_at=A_MOMENT_AGO, platform=platform, conversation_id=room,
                scope="fixture", path="out/f", destination="chat", sha256="0" * 64, size_bytes=9,
                media_type="application/pdf", title=title, tag_id="fixture", operation_id=uuid4(),
                blob_key="0" * 64))
        await world.place(ALICE, label="place of the circle", saved_in="c1", saved_id="p1")
        await music_wire.SqlMusicStore(engine).remember(
            UNIT, [FoundTrack("fixture-at", "Fixture song", None, 200)])
        yield made
    finally:
        await engine.dispose()


async def _agree(shown: Shown, expected: dict[str, frozenset[str]]) -> None:
    for who in PEOPLE:
        may = {key for key, people in expected.items() if who in people}
        assert await shown.page(who) == may, f"the pages of {who}"
        assert await shown.chat(who) == may, f"the private chat of {who}"


async def test_each_page_and_the_private_chat_give_one_answer(shown: Shown) -> None:
    await _agree(shown, AS_IT_IS)


async def test_outside_a_page_has_only_what_every_shared_room_it_is_from_may_show(
    shown: Shown,
) -> None:
    """As an MCP client of the person's is told: nothing of a private chat, theirs or not."""
    for who in PEOPLE:
        may = {key for key, people in AS_IT_IS.items() if who in people}
        for reads in (shown.gallery().for_outside().list_media,
                      shown.attachments().for_outside().list_files):
            read = await reads(who, unit=UNIT, limit=50)
            names = {(one.medium.file if hasattr(one, "medium") else one.file).name
                     for one in _whole(read)}
            of_page = {name for name in shown.files if name.endswith(
                ".jpg" if reads.__name__ == "list_media" else ".pdf")}
            assert names == {name for name in may & of_page
                             if not name.startswith("sent-in-alices-chat")}, (who, reads.__name__)
        made = ExportReads(
            store=SqlComputerExportStore(shown.world.engine),
            clearances=for_outside(shown.pages), primary_room=lambda _platform, room: room)
        assert {one.export.title for one in _whole(await made.list_exports(who))} == {
            title for title in may & set(MADE) if title != "made-in-alices-chat"}


async def _joins(shown: Shown) -> dict[str, frozenset[str]]:
    await _put(shown, GAMES, *PEOPLE)
    return {"made-in-games": ALL, **_files("sent-in-games", ALL),
            **_files("sent-in-friends-from-games", ALL),
            "people of games": ALL}


async def _leaves(shown: Shown) -> dict[str, frozenset[str]]:
    await _put(shown, ROOM, ALICE, BOB)
    return {
        **_files("sent-in-friends", OF_GAMES), "made-in-friends": OF_GAMES,
        "people of friends": OF_GAMES,
        **_where(alice=OF_GAMES, bob=OF_GAMES, carol={CAROL}),
        "place of the unit": OF_GAMES, "song": OF_GAMES}


async def _changes_groups(shown: Shown) -> dict[str, frozenset[str]]:
    left = await _leaves(shown)
    return {**left, **await _joins(shown), **_files("sent-in-friends-from-games", OF_GAMES),
            "place of the unit": ALL, "song": ALL}


async def _leaves_the_circle(shown: Shown) -> dict[str, frozenset[str]]:
    shown.world.circles["c1"] -= {BOB}
    return _where(bob=NOBODY)


async def _pauses(shown: Shown) -> dict[str, frozenset[str]]:
    await shown.world.shares(BOB, WireState.SHARING_OFF, at=NOW - timedelta(minutes=1))
    return {"where bob is": NOBODY, "where bob was": frozenset({BOB})}


async def _location_off(shown: Shown) -> dict[str, frozenset[str]]:
    del shown.world.loc_units[ROOM]
    return _where(alice={ALICE}, bob={BOB}, carol={CAROL})


async def _a_guest_comes(shown: Shown) -> dict[str, frozenset[str]]:
    """Somebody Nora does not know is on the list of Friends, and reads nobody's page."""
    await shown.world.bindings.record_observation(SourceObservation(
        "fixture", "list", ROOM_SCOPE, 1, "fixture-seen", "seen", unnamed=1, platform="signal"))
    return {}


@pytest.mark.parametrize("change", [
    _joins, _leaves, _changes_groups, _leaves_the_circle, _pauses, _location_off, _a_guest_comes])
async def test_after_a_change_among_the_people_each_page_still_answers_as_the_chat(
    shown: Shown, change: Any,
) -> None:
    await _agree(shown, AS_IT_IS)
    await _agree(shown, {**AS_IT_IS, **await change(shown)})


@pytest.mark.parametrize("shut_out", [False, True])
async def test_a_room_where_anyone_may_look_shows_its_files_to_everybody_and_no_more(
    shown: Shown, shut_out: bool,
) -> None:
    """Carol is in no other room now: she has its files and nothing of the unit, and not even those
    while she is shut out of it."""
    left = {**AS_IT_IS, **await _leaves(shown)}
    await shown.world.opened(PLAZA, ALICE)
    view = room_address(*PLAZA)
    await shown.world.statements.change(operation_id=str(uuid4()), add=[
        Statement(ANYONE, Action.VIEW, view, Effect.ALLOW, authored()),
        *([Statement(Identity(CAROL), Action.VIEW, view, Effect.DENY, authored())]
          if shut_out else ())])
    room = {"room": PLAZA[1], "origin_room": ":".join(PLAZA)}
    for ending in _KINDS:
        await shown.sent(f"sent-in-plaza.{ending}", room)
    await _agree(shown, {**left, **_files("sent-in-plaza", OF_GAMES if shut_out else ALL)})


async def _read(shown: Shown, who: str) -> dict[str, str]:
    """How each page answers, by its name."""
    pages = shown.map()
    seen = await shown.reach().seen_by(who)
    return {
        "pictures": (await shown.gallery().list_media(who, unit=UNIT, limit=50)).outcome,
        "files": (await shown.attachments().list_files(who, unit=UNIT, limit=50)).outcome,
        "map": (await pages.positions.list_positions(who)).outcome,
        "days": (await pages.days.stays(who, since=hour(0), until=hour(24), person=None,
                                        cursor=None, limit=50)).outcome,
        "places": (await shown.saved().list(who, cursor=None, limit=50)).outcome,
        "exports": (await shown.made().list_exports(who)).outcome,
        "music": (await shown.music().list(who, UNIT)).outcome,
        "people": ReadOutcome.UNAVAILABLE if seen is None else ReadOutcome.OK}


async def test_where_nobody_can_say_who_is_in_a_room_every_page_is_unavailable(
    shown: Shown,
) -> None:
    assert set((await _read(shown, ALICE)).values()) == {ReadOutcome.OK}

    async def down(questions: Any) -> Any:
        return tuple(check_unavailable("store-down") for _ in questions)

    shown.world.authority.check_many = down  # type: ignore[method-assign]
    assert set((await _read(shown, ALICE)).values()) == {ReadOutcome.UNAVAILABLE}


async def test_while_some_rooms_cannot_be_listed_no_page_is_told_as_if_it_were_whole(
    shown: Shown,
) -> None:
    """Also those of a unit that is in no list, since all its rooms are missing."""
    shown.unlisted = frozenset({UNIT})
    answers = await _read(shown, ALICE)
    assert {page for page, answer in answers.items() if answer is ReadOutcome.OK} == {"people"}
    shown.unlisted = frozenset({"unit-of-missing-rooms"})
    answers = await _read(shown, ALICE)
    assert answers["exports"] is ReadOutcome.UNAVAILABLE
    assert answers["music"] is ReadOutcome.OK  # It is asked of one unit, whose rooms are known.


@pytest.mark.parametrize("read_since", [False, True])
async def test_where_nobody_can_say_who_shares_only_what_tells_of_places_is_unavailable(
    shown: Shown, read_since: bool,
) -> None:
    """Also where the circles could be read again right after access could not say."""
    shown.circles_down, shown.circles_read_since = True, read_since
    answers = await _read(shown, ALICE)
    assert {page for page, answer in answers.items() if answer is ReadOutcome.UNAVAILABLE} == {
        "map", "days", "places"}


async def _in_no_group(shown: Shown) -> None:
    for room in (ROOM, GAMES):
        await _put(shown, room, BOB, CAROL)


@pytest.mark.parametrize("change", [_location_off, _in_no_group])
async def test_ones_own_places_are_never_missing_from_a_page_because_circles_were_not_read(
    shown: Shown, change: Any,
) -> None:
    await change(shown)
    assert {"where alice is", "where alice was", "place of the circle"} <= await shown.page(ALICE)
    shown.pages_circles_fail = CircleUnavailableError("not read")
    answers = await _read(shown, ALICE)
    assert {answers[page] for page in ("map", "days", "places")} == {ReadOutcome.UNAVAILABLE}


async def test_where_no_circle_can_be_read_at_all_the_places_of_the_unit_are_still_shown(
    shown: Shown,
) -> None:
    """An installation that asks nobody where people are has nothing that was not read. One where
    a room tells locations all the same is not wired, and never says that nobody is anywhere."""
    w = shown.world
    access = IdentityAccess(
        bindings=w.bindings, authority=w.authority, topology=w.topology)
    for ask in (ManagedPresenceAccounts(w.bindings).current_circles,
                access.current_circles):
        with pytest.raises(NoCircleSourceError) as none:
            await ask()
    shown.pages_circles_fail = none.value
    answers = await _read(shown, ALICE)
    assert {answers[page] for page in ("map", "days", "places")} == {ReadOutcome.UNAVAILABLE}
    await _location_off(shown)
    answers = await _read(shown, ALICE)
    assert {answers[page] for page in ("map", "days", "places")} == {ReadOutcome.OK}
    assert "place of the unit" in await shown.page(ALICE)


async def test_a_page_of_forty_pictures_takes_as_many_statements_as_one_of_two(
    shown: Shown,
) -> None:
    asked: list[str] = []

    @sa.event.listens_for(shown.world.engine.sync_engine, "before_cursor_execute")
    def _count(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        asked.append(statement)

    costs = []
    for more in (0, 38):
        for n in range(more):
            await shown.sent(f"more-{n}.jpg", FILES["sent-in-friends.jpg"])
        asked.clear()
        page = _whole(await shown.gallery().list_media(CAROL, unit=UNIT, limit=50))
        costs.append((len(page), len(asked)))
    (few, before), (many, after) = costs
    assert (few, many) == (1, 39) and before == after
