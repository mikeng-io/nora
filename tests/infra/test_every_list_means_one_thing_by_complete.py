"""Every v1 list means one thing by `complete`: nothing is missing that its cursor will not bring.

A page that only another page follows is complete; the cursor says there is more. The census is
the registered collection routes (both doors): each is walked here with more rows than a page, or
named with why it cannot page, so a new route fails this test until someone places it.
"""

from __future__ import annotations

import functools
from collections.abc import Awaitable, Callable
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from nora.app.api import build_private_door, build_public_door, private_routes, public_routes
from nora.app.operator_door import OperatorParts, operator_routes
from nora.app.public_door import may_speak
from nora.app.settings_api import DoorSettings
from nora.app.usage_api import PassesQuery, UsageReads
from nora.conversation.app.drafts import DraftReads
from nora.conversation.domain.drafts import Draft, DraftRoom
from nora.domain.access_contract import Action, Effect, Identity, Statement, authored
from nora.domain.clearance import Clearance
from nora.domain.identity import room_handle
from nora.domain.managed import room_scope_id
from nora.domain.resource_registry import room_address
from nora.domain.rollup import room_key
from nora.domain.usage import ModelCall
from nora.infra.sql.setting_reads import ConfigurationChange, change_id
from nora.infra.sql.usage import CallRow, SqlUsage
from nora.location.app.places import PlaceReads
from nora.location.domain.positions import Reach
from nora.location.domain.saved_places import UnitPlace
from nora.media import AttachmentReads
from nora.media.app.gallery import GalleryReads
from nora.media.app.room_access import Authority
from nora.media.domain.attachments import FileKey, FilePage, FilePlace, SentFile
from nora.media.domain.gallery import MediumKey, PostMedium
from nora.memory import OfferReads, SqlOfferHolders
from nora.memory.app.member_posts import PostPeople, SeenPosts
from nora.memory.app.situations import SituationReads
from nora.memory.domain.situations import SituationsAsked
from nora.memory.wire import SqlLessons
from nora.music.app.reads import MusicReads
from nora.music.domain.model import StoredSong
from nora.obs.metrics import Metrics
from nora.people import AuthorityService, DoorPeople, PeopleInReach
from nora.people.domain.people_in_reach import KnownPerson, ListedPeople
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore, FakeTopologySource
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord
from tests.infra.test_graph_holdings import NOW, _iso, ago, claim, make_door
from tests.infra.test_graph_threads import A, _Bindings, _Graph, _reads
from tests.infra.test_graph_threads import scenario as scenario
from tests.infra.test_graph_threads import world as world
from tests.infra.test_offers import Offers
from tests.infra.test_retrieval_scope import ROOM, UNIT
from tests.unit.test_direct_transcript_reads import FakeDirectAccess, hit
from tests.web.past_days_world import HEADERS as PAST_HEADERS
from tests.web.past_days_world import build_world, hour
from tests.web.test_computer_exports_api_v1 import PDF, _Files
from tests.web.test_documents_api_v1 import SHA_1, SHA_2, _rev
from tests.web.test_documents_blobs_api_v1 import HEADERS_A, ROOM_A, _setup_world
from tests.web.test_graph_messages_api_v1 import HEADERS as MESSAGES_HEADERS
from tests.web.test_graph_messages_api_v1 import _door as messages_door
from tests.web.test_management_reach_api import HALL, SPACE, _getter, _h, _seeded, ids_of
from tests.web.test_management_reads_api import HEADERS_A as HEADERS_A_READS
from tests.web.test_management_reads_api import TOKEN_A, _give, _mint, _register_signal
from tests.web.test_portal_contract import _every_route

Key = tuple[str, ...]
Page = tuple[bool, str | None]
Fetch = Callable[[str | None], Awaitable[Page]]

#: Why a registered route is not walked: it cannot page, so it never answers with a cursor.
CANNOT_PAGE: dict[Key, str] = {
    ("management", "accounts"): "answers the whole list in one page",
    ("management", "sessions"): "answers the whole list in one page",
    ("management", "links"): "answers the whole list in one page",
    ("management", "proofs"): "answers the whole list in one page",
    ("management", "client-sign-ins"): "answers the whole list in one page",
    ("management", "connections"): "answers the whole list in one page",
    ("management", "rooms"): "answers the whole list in one page",
    ("management", "settings"): "answers the whole list in one page",
    ("management", "set-up-steps"): "answers the whole list in one page",
    ("management", "instances"): "answers the whole list in one page",
    ("management", "doctrine-layers"): "answers in one page, false where no start recorded any",
    ("system", "health"): "answers the whole list in one page",
    ("system", "health", "interruptions"): "answers in one page, whose `covers` says what it holds",
    ("presence", "activity"): "answers in one page, false where somebody could not be told of",
    ("voice", "call-offers"): "there is one, or none for whoever may not call",
    ("system", "installations"): "there is one, and it is the whole list",
    ("system", "setups"): "there is one, and it is the whole list",
    ("presence", "statistics"): "one answer for one person",
    ("system", "own-credentials"): "one answer for the one connection a service is of",
    ("system", "queues"): "answers the whole list in one page",
    ("files", "media", "marks"): "answers the whole list in one page",
    ("files", "references"): "answers the whole list in one page",
    ("management", "pass-counts"): "there is one, and it is the whole list",
    ("management", "prices"): "answers the whole list in one page",
    ("management", "usage"): "answers in one page, false while something is left out of its sums",
    ("system", "tools"): "answers the whole list in one page",
    ("system", "skills"): "answers in one page, false when a unit holds more than one read opens",
    ("management", "notified-devices"): "answers the whole list in one page",
    ("music", "lists"): "a unit has one list",
    ("graph", "rooms"): "answers the whole list in one page",
    ("graph", "claims"): "cut at its limit with no cursor to go on, so false past the limit",
    ("presence", "positions"): "cut at its limit with no cursor to go on, so false past the limit",
}


async def _follow(fetch: Fetch) -> list[Page]:
    pages: list[Page] = []
    cursor: str | None = None
    while len(pages) < 20:
        complete, cursor = await fetch(cursor)
        pages.append((complete, cursor))
        if cursor is None:
            return pages
    raise AssertionError("a walk of a handful of rows did not end")


def _over_http(client: Any, path: str, headers: dict[str, str]) -> Fetch:
    async def fetch(cursor: str | None) -> Page:
        joined = "&" if "?" in path else "?"
        response = await client.get(path + (f"{joined}cursor={cursor}" if cursor else ""),
                                    headers=headers)
        body = await response.json()
        assert body["outcome"] == "ok", body
        return body["payload"]["complete"], body["payload"]["next_cursor"]
    return fetch


async def _files_world(aiohttp_client: Any) -> tuple[Any, Any, Any]:
    files = _Files()
    app, store, *_ = await _setup_world(blob_store=files.blobs, exports=files.store)
    return await aiohttp_client(app), store, files


async def _documents(env: dict[str, Any]) -> list[Page]:
    client, store, _ = await _files_world(env["aiohttp_client"])
    for n in range(3):
        await store.create(document_id=uuid4(), platform=ROOM_A[0], conversation_id=ROOM_A[1],
                           created_by="alice", revision=_rev(f"Doc-{n}"))
    return await _follow(_over_http(client, "/v1/files/documents?limit=1", HEADERS_A))


async def _revisions(env: dict[str, Any]) -> list[Page]:
    client, store, _ = await _files_world(env["aiohttp_client"])
    doc = uuid4()
    await store.create(document_id=doc, platform=ROOM_A[0], conversation_id=ROOM_A[1],
                       created_by="alice", revision=_rev("v1", sha=SHA_1))
    await store.add_revision(document_id=doc, base_revision=1, revision=_rev("v2", sha=SHA_2))
    await store.add_revision(document_id=doc, base_revision=2, revision=_rev("v3", sha="3" * 64))
    path = f"/v1/files/documents/{doc}/revisions?limit=1"
    return await _follow(_over_http(client, path, HEADERS_A))


async def _exports(env: dict[str, Any]) -> list[Page]:
    client, _, files = await _files_world(env["aiohttp_client"])
    for n in range(3):
        await files.add(PDF, title=f"t{n}", at=n)
    return await _follow(_over_http(client, "/v1/files/exports?limit=1", HEADERS_A))


async def _messages(env: dict[str, Any]) -> list[Page]:
    lines = tuple(hit(n, f"line {n}") for n in (1, 2, 3))
    client = await messages_door(env["aiohttp_client"], lines)
    path = "/v1/graph/messages?room=accounts&limit=1"
    return await _follow(_over_http(client, path, MESSAGES_HEADERS))


async def _management(env: dict[str, Any], path: Callable[[dict[Any, str]], str]) -> list[Page]:
    world = await _seeded(env["tmp_path"])
    client = await env["aiohttp_client"](world.door())
    return await _follow(_over_http(client, path(await ids_of(_getter(client))), _h("spaceadmin")))


async def _resources(env: dict[str, Any]) -> list[Page]:
    return await _management(env, lambda _: "/v1/management/resources?limit=1")


async def _statements(env: dict[str, Any]) -> list[Page]:
    return await _management(
        env, lambda ids: f"/v1/management/statements?resource={ids[HALL]}&limit=1")


async def _subjects(env: dict[str, Any]) -> list[Page]:
    return await _management(
        env, lambda ids: f"/v1/management/subjects?within={ids[HALL]}&limit=1")


async def _people(env: dict[str, Any]) -> list[Page]:
    return await _management(
        env, lambda ids: f"/v1/management/people?within={ids[SPACE]}&limit=1")


async def _access_changes(env: dict[str, Any]) -> list[Page]:
    return await _management(
        env, lambda ids: f"/v1/management/changes?resource={ids[HALL]}&limit=1")
class _Listed:
    """One room that lists alice and three more people, last seen whole just now."""

    async def listed(self, _viewer: str, rooms: Any) -> ListedPeople:
        people = {who: KnownPerson(who, who.title()) for who in ("alice", "ada", "ben", "cat")}
        return ListedPeople(people, {room: frozenset(people) for room in rooms})

    async def list_observed(self, _rooms: Any) -> Any:
        return NOW


async def _room_people(env: dict[str, Any], path: str) -> list[Page]:
    bindings, sessions, statements = (
        FakeBindingStore(), FakeSessionAuthority(), FakeStatementRecord())
    topology = FakeTopologySource(rooms={room_scope_id("signal", "conv-hikers"): UNIT},
                                  units={UNIT})
    authority = AuthorityService(bindings, statements, FakeGrantStore(statements), topology)
    await _register_signal(bindings, person_id="alice", phone="+15550103333",
                           display_name="Alice")
    _mint(sessions, token=TOKEN_A, person_id="alice")
    await _give(statements, Statement(
        Identity("alice"), Action.VIEW, room_address("signal", "conv-hikers"), Effect.ALLOW,
        authored()))
    reach = PeopleInReach(topology=topology, authority=authority, reads=_Listed(),
                          room_label=lambda _platform, _room: "")
    looks: Any = None  # neither how people are drawn nor who is in a room is asked here
    client = await env["aiohttp_client"](build_public_door(
        routes=public_routes(
            bindings=bindings, sessions=sessions, topology=topology, authority=authority,
            room_label=lambda _platform, _room: "", people=DoorPeople(
                reach, looks, {}, looks)),
        metrics=Metrics(), bindings=bindings, sessions=sessions))
    room = room_handle(room_key("signal", "conv-hikers"))
    return await _follow(_over_http(client, path.format(room=room), HEADERS_A_READS))


async def _identities(env: dict[str, Any]) -> list[Page]:
    walked = await _room_people(env, "/v1/management/identities?limit=2")
    return walked + await _room_people(env, "/v1/management/identities?room={room}&limit=2")


async def _members(env: dict[str, Any]) -> list[Page]:
    return await _room_people(env, "/v1/management/rooms/{room}/members?limit=1")


async def _threads(env: dict[str, Any]) -> list[Page]:
    for n in range(3):
        await env["world"].intention(env["room"], content=f"Thread {n}")
    reads = _reads(_Graph(env["scenario"]))

    async def fetch(cursor: str | None) -> Page:
        read = await reads.list_threads(A, unit=UNIT, limit=1, cursor=cursor)
        assert read.payload is not None, read
        return read.payload.complete, read.payload.next_cursor
    return await _follow(fetch)


async def _holdings(env: dict[str, Any]) -> list[Page]:
    door = await make_door(env["scenario"], env["aiohttp_client"])
    for n in range(3):
        await claim(env["scenario"], f"claim:walk-{n}", at=ago(hours=n + 1))

    async def fetch(cursor: str | None) -> Page:
        ask = {"cursor": cursor} if cursor else {}
        page = await door.payload(limit=1, until=_iso(NOW), **ask)
        return page["complete"], page["next_cursor"]
    return await _follow(fetch)


async def _situations(env: dict[str, Any]) -> list[Page]:
    for n in range(3):
        await claim(env["scenario"], f"claim:matter-{n}", at=ago(hours=n + 1), sort="ongoing")
    graph = _Graph(env["scenario"])
    reads = SituationReads(graph=graph.engine, bindings=_Bindings(), viewer_access=graph.ask,
                           screen=lambda _text: None, read_timeout=60)

    async def fetch(cursor: str | None) -> Page:
        read = await reads.list_situations(
            A, unit=UNIT, asked=SituationsAsked(), cursor=cursor, limit=1)
        assert read.payload is not None, read
        return read.payload.complete, read.payload.next_cursor
    return await _follow(fetch)


async def _lessons(env: dict[str, Any]) -> list[Page]:
    scenario = env["scenario"]
    for n in range(3):
        await scenario.claim(f"walk-lesson-{n}", part="lesson", content=f"Generated habit {n}")
    parts = OperatorParts(lessons=SqlLessons(scenario.engine), units=scenario.policy.named_units)
    client = await env["aiohttp_client"](build_private_door(
        routes=operator_routes(parts), metrics=Metrics(), token="generated"))  # noqa: S106
    return await _follow(_over_http(
        client, f"/v1/graph/lessons?unit={UNIT}&limit=1", {"Authorization": "Bearer generated"}))


class _Played:
    """A unit's three played songs, in the store's order and after a place in it."""

    songs = tuple(StoredSong(id=str(uuid4()), unit=UNIT, locator=f"at-{n}", title=f"Song {n}",
                             by=None, seconds=200, played_at=ago(hours=n), last_added_by=None)
                  for n in (1, 2, 3))

    async def history(self, _unit: str, *, after: Any, limit: int) -> tuple[StoredSong, ...]:
        left = [s for s in self.songs if after is None or (s.played_at, s.id) < after]
        return tuple(left[:limit])


async def _songs(_env: dict[str, Any]) -> list[Page]:
    async def opens(_person: str, unit: str) -> bool:
        return unit == UNIT

    async def names(_people: frozenset[str]) -> dict[str, str]:
        return {}

    played: Any = _Played()
    reads = MusicReads(store=played, opens=opens, names=names, source=played, blobs=None)

    async def fetch(cursor: str | None) -> Page:
        read = await reads.history("alice", UNIT, cursor=cursor, limit=1)
        assert read.payload is not None, read
        return read.payload.complete, read.payload.next_cursor
    return await _follow(fetch)


async def _past_day(env: dict[str, Any], collection: str) -> list[Page]:
    past = env.get("past")
    if past is None:
        past = env["past"] = await build_world(env["scenario"].engine)
        for n in range(3):
            for who in ("alice", "bob"):
                await past.stay(who, hour(3 * n + 1), hour(3 * n + 2))
                await past.trip(who, hour(3 * n + 2.1), hour(3 * n + 2.4))
    client = await env["aiohttp_client"](past.app())
    path = f"/v1/presence/{collection}?date=2026-12-18&limit=1"
    return await _follow(_over_http(client, path, PAST_HEADERS))


def _whole_unit(viewer: str) -> Clearance:
    return Clearance(frozenset(), frozenset(), unit=True, oneself=viewer)


class _Saved:
    """A unit's three saved places, their saver, and nobody who shares a circle."""

    async def of_units(self, _units: frozenset[str]) -> tuple[UnitPlace, ...]:
        return tuple(UnitPlace(
            id=f"place:{n}", unit=UNIT, name=f"Place {n}", lat=1.0, lng=1.0, radius_m=75.0,
            note=None, saved_by="alice", saved_at=ago(hours=n), revision=1) for n in (1, 2, 3))

    async def canonical_person(self, _person: str) -> None:
        return None

    async def clearances(self, viewer: str) -> dict[str, Clearance]:
        return {UNIT: _whole_unit(viewer)}

    async def reach(self, viewer: str) -> Reach:
        return Reach(viewer, await self.clearances(viewer), {})

    async def position_targets(self, _ids: Any, _admitted: Any) -> tuple[dict[str, str], list[Any]]:
        return {}, []

    async def provided(self, _scopes: Any) -> tuple[Any, ...]:
        return ()

    async def homes_of(self, _residents: Any) -> dict[Any, Any]:
        return {}


async def _places(_env: dict[str, Any]) -> list[Page]:
    async def units(_person: str) -> tuple[str, ...]:
        return (UNIT,)

    saved: Any = _Saved()
    reads = PlaceReads(store=saved, positions=saved, bindings=saved, member_units=units,
                       location_unit=lambda _platform, _room: None)

    async def fetch(cursor: str | None) -> Page:
        read = await reads.list("alice", cursor=cursor, limit=1)
        assert read.payload is not None, read
        return read.payload.complete, read.payload.next_cursor

    return await _follow(fetch)


class _Made:
    """Three waiting drafts, in the store's order and after a place in it."""

    drafts = tuple(Draft(id=uuid4(), asker=A, said_as="Ada", source=DraftRoom("portal", A),
                         room=DraftRoom("signal", "generated-room"), text=f"Draft {n}",
                         made_at=ago(hours=n), open_until=NOW, state="waiting")
                   for n in (1, 2, 3))

    async def page(
        self, _askers: Any, *, before: Any, limit: int, within: Any = None,
    ) -> tuple[Draft, ...]:
        left = [d for d in self.drafts if before is None or (d.made_at, d.id) < before]
        return tuple(left[:limit])


async def _drafts(_env: dict[str, Any]) -> list[Page]:
    async def rooms(_person: str) -> Any:
        return SimpleNamespace(rooms=frozenset())

    made: Any = _Made()
    reads = DraftReads(
        drafts=made, access=FakeDirectAccess(), viewer_access=rooms, screen=lambda _text: None)

    async def fetch(cursor: str | None) -> Page:
        read = await reads.list_drafts(A, cursor=cursor, limit=1)
        assert read.payload is not None, read
        return read.payload.complete, read.payload.next_cursor
    return await _follow(fetch)


async def _offers(env: dict[str, Any]) -> list[Page]:
    offers, graph = Offers(env["world"]), _Graph(env["scenario"])
    matter = await env["world"].intention(env["room"], content="Plan the generated dinner")
    for n in range(3):
        made = await offers.put([A], matter=matter, question=f"Generated question {n}?")
        assert made["status"] == "ok", made
    reads = OfferReads(
        graph=graph.engine, bindings=_Bindings(), viewer_access=graph.ask,
        screen=lambda _text: None, holders=SqlOfferHolders(offers.engine), clock=offers.clock,
        taken=True, may_speak=functools.partial(may_speak, offers))

    async def fetch(cursor: str | None) -> Page:
        read = await reads.list_offers(A, unit=UNIT, cursor=cursor, limit=1)
        assert read.payload is not None, read
        return read.payload.complete, read.payload.next_cursor
    return await _follow(fetch)


class _HeldPosts:
    """A unit's three posts of one picture, and a viewer who may see them all."""

    rows = tuple(PostMedium(
        key=MediumKey(uuid4(), 1), unit=UNIT, graph_id=f"post-{n}", network="generated",
        poster="alice", shared_at=ago(hours=n), sha256=f"{n}" * 64, media_type="image/webp",
        size=9, in_post=1, small=None, width=None, height=None, seconds=None) for n in (1, 2, 3))

    async def page(
        self, _unit: str, _chosen: Any, *, after: Any, limit: int, texts: bool,
    ) -> tuple[tuple[PostMedium, ...], bool]:
        left = [r for r in self.rows if after is None or r.shared_at < after.shared_at]
        return tuple(left[:limit]), True

    async def read(
        self, _viewer: str, _unit: str, load: Any, posters: Any, *, naming: bool = True,
    ) -> Any:
        loaded = await load()
        return SeenPosts(loaded, dict.fromkeys(posters(loaded), PostPeople(None, ())),
                         named=naming, complete=True)


async def _media(_env: dict[str, Any]) -> list[Page]:
    held: Any = _HeldPosts()
    reads = GalleryReads(store=held, posts=held, screen=lambda text: None)

    async def fetch(cursor: str | None) -> Page:
        read = await reads.list_media("alice", unit=UNIT, cursor=cursor, limit=1)
        assert read.payload is not None, read
        return read.payload.complete, read.payload.next_cursor
    return await _follow(fetch)


class _HeldFiles:
    """Three files of one direct room."""

    async def page(self, _scope: Any, *, after: Any, limit: int) -> FilePage:
        start = 0 if after is None else after.key.position
        rows = tuple(SentFile(FileKey("0" * 64, n), n, NOW, None, None, "0" * 64, "", 1, None)
                     for n in range(start + 1, 4))
        more = len(rows) > limit
        return FilePage(rows[:limit], FilePlace(UNIT, 9, rows[limit - 1].key) if more else None)


async def _attachments(_env: dict[str, Any]) -> list[Page]:
    async def clearances(viewer: str, _unit: str | None = None) -> dict[str, Clearance]:
        return {UNIT: _whole_unit(viewer)}

    async def nobody(_ids: Any) -> Any:
        return {}

    async def shown(_viewer: str, rows: Any) -> Any:
        return {row: ("k",) * row for row in rows}

    held: Any = _HeldFiles()
    reads = AttachmentReads(store=held, screen=lambda text: None, authority=Authority(
        clearances=clearances, people=nobody, line_keys=shown,
        primary_room=str.__add__, room_label=str.__add__))

    async def fetch(cursor: str | None) -> Page:
        read = await reads.list_files("alice", unit=UNIT, cursor=cursor, limit=1)
        assert read.payload is not None, read
        return read.payload.complete, read.payload.next_cursor
    return await _follow(fetch)


async def _passes(env: dict[str, Any]) -> list[Page]:
    record = SqlUsage(env["scenario"].engine)
    await record.add_calls([
        CallRow(ModelCall(ago(hours=n), "talking", "m", 1, "ok"), UNIT, f"pass-{n}", "called")
        for n in (1, 2, 3)])
    reads = UsageReads(record, "UTC", str)

    async def fetch(cursor: str | None) -> Page:
        page = await reads.passes(PassesQuery(), cursor, 1)
        return page.complete, page.next_cursor
    return await _follow(fetch)


class _HeldChanges:
    """Three changes of one setting, the newest first, and those after a place among them."""

    rows = tuple(ConfigurationChange(f"generated-{n}", "setting", "llm.model", None,
                                     f"generated/{n}", None, ago(hours=n)) for n in (1, 2, 3))

    async def configuration_changes(
        self, *, kinds: Any, limit: int, before: Any = None,
    ) -> tuple[Any, ...]:
        left = [r for r in self.rows
                if before is None or (r.at, change_id(r)) < before]
        return tuple(left[:limit])


async def _configuration_changes(_env: dict[str, Any]) -> list[Page]:
    async def nobody(_ids: Any) -> Any:
        return {}

    unused: Any = None
    held: Any = _HeldChanges()
    reads = DoorSettings(cfg=unused, record=held, requests=unused, names=nobody)

    async def fetch(cursor: str | None) -> Page:
        page = await reads.changes(frozenset(), cursor, 1)
        return page.complete, page.next_cursor
    return await _follow(fetch)


WALKED: dict[Key, Callable[[dict[str, Any]], Awaitable[list[Page]]]] = {
    ("files", "attachments"): _attachments,
    ("files", "documents"): _documents,
    ("files", "documents", "revisions"): _revisions,
    ("files", "exports"): _exports,
    ("files", "media"): _media,
    ("graph", "messages"): _messages,
    ("graph", "threads"): _threads,
    ("graph", "holdings"): _holdings,
    ("graph", "situations"): _situations,
    ("graph", "drafts"): _drafts,
    ("graph", "lessons"): _lessons,
    ("graph", "offers"): _offers,
    ("music", "songs"): _songs,
    ("presence", "stays"): partial(_past_day, collection="stays"),
    ("presence", "trips"): partial(_past_day, collection="trips"),
    ("presence", "times-together"): partial(_past_day, collection="times-together"),
    ("management", "identities"): _identities,
    ("presence", "places"): _places,
    ("management", "resources"): _resources,
    ("management", "rooms", "members"): _members,
    ("management", "statements"): _statements,
    ("management", "subjects"): _subjects,
    ("management", "people"): _people,
    ("management", "changes"): _access_changes,
    ("management", "passes"): _passes,
    ("management", "configuration-changes"): _configuration_changes,
}


def _registered() -> dict[Key, bool]:
    """Every collection route and sub-collection both doors serve, with whether it pages."""
    found: dict[Key, bool] = {}
    for route in (*_every_route(public_routes), *_every_route(private_routes)):
        base = (route.contract.value, route.collection)
        found[base] = route.paged
        if route.sub_collection is not None:
            found[(*base, route.sub_collection.name)] = route.sub_collection.paged
    return found


def _unplaced() -> list[str]:
    """What the census finds that this test neither walks nor excuses, and the reverse."""
    registered = _registered()
    placed = {*WALKED, *CANNOT_PAGE}
    faults = [f"{'/'.join(key)}: a route nobody placed in WALKED or CANNOT_PAGE"
              for key in sorted(registered.keys() - placed)]
    faults += [f"{'/'.join(key)}: placed here but no longer a registered route"
               for key in sorted(placed - registered.keys())]
    faults += [f"{'/'.join(key)}: listed as unable to page but declared paged"
               for key in sorted(CANNOT_PAGE.keys() & registered.keys()) if registered[key]]
    faults += [f"{'/'.join(key)}: walked here but not declared paged"
               for key in sorted(WALKED.keys() & registered.keys()) if not registered[key]]
    return faults


async def test_a_page_with_a_cursor_and_nothing_missing_is_complete_on_every_list(
    aiohttp_client: Any, tmp_path: Path, scenario: Any, world: Any,
) -> None:
    env = {"aiohttp_client": aiohttp_client, "tmp_path": tmp_path, "scenario": scenario,
           "world": world, "room": ROOM}
    faults = _unplaced()
    for key, walk in WALKED.items():
        pages = await walk(env)
        if len(pages) < 2 or pages[0][1] is None:
            faults.append(f"{'/'.join(key)}: walked {len(pages)} page(s); seed more than a page")
        faults += [f"{'/'.join(key)}: page {n} says complete=false though nothing is missing"
                   for n, (complete, _) in enumerate(pages, 1) if not complete]
    assert not faults, "\n".join(faults)
