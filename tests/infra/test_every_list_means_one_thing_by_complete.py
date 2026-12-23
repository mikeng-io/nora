"""Every v1 list means one thing by `complete`: nothing is missing that its cursor will not bring.

A page that only another page follows is complete; the cursor says there is more. The census is
the registered collection routes (both doors): each is walked here with more rows than a page, or
named with why it cannot page, so a new route fails this test until someone places it.
"""

from __future__ import annotations

import functools
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from nora.app.api import private_routes, public_routes
from nora.app.public_door import may_speak
from nora.conversation.app.drafts import DraftReads
from nora.conversation.domain.drafts import Draft, DraftRoom
from nora.memory import OfferReads, SqlOfferHolders
from nora.music.app.reads import MusicReads
from nora.music.domain.model import StoredSong
from tests.infra.test_graph_holdings import NOW, _iso, ago, claim, make_door
from tests.infra.test_graph_threads import A, _Bindings, _Graph, _reads
from tests.infra.test_graph_threads import scenario as scenario
from tests.infra.test_graph_threads import world as world
from tests.infra.test_offers import Offers
from tests.infra.test_retrieval_scope import ROOM, UNIT
from tests.unit.test_direct_transcript_reads import FakeDirectAccess, hit
from tests.web.test_computer_exports_api_v1 import PDF, _Files
from tests.web.test_documents_api_v1 import SHA_1, SHA_2, _rev
from tests.web.test_documents_blobs_api_v1 import HEADERS_A, ROOM_A, _setup_world
from tests.web.test_graph_messages_api_v1 import HEADERS as MESSAGES_HEADERS
from tests.web.test_graph_messages_api_v1 import _door as messages_door
from tests.web.test_management_reach_api import HALL, SPACE, _getter, _h, _seeded, ids_of
from tests.web.test_portal_contract import _every_route

Key = tuple[str, ...]
Page = tuple[bool, str | None]
Fetch = Callable[[str | None], Awaitable[Page]]

#: Why a registered route is not walked: it cannot page, so it never answers with a cursor.
CANNOT_PAGE: dict[Key, str] = {
    ("management", "identities"): "answers the whole list in one page",
    ("management", "accounts"): "answers the whole list in one page",
    ("management", "sessions"): "answers the whole list in one page",
    ("management", "rooms"): "answers the whole list in one page",
    ("system", "health"): "answers the whole list in one page",
    ("system", "health", "interruptions"): "answers in one page, whose `covers` says what it holds",
    ("system", "installations"): "there is one, and it is the whole list",
    ("system", "queues"): "answers the whole list in one page",
    ("system", "tools"): "answers the whole list in one page",
    ("system", "skills"): "answers in one page, false when a unit holds more than one read opens",
    ("music", "lists"): "a unit has one list",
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


class _Played:
    """A unit's three played songs, in the store's order and after a place in it."""

    songs = tuple(StoredSong(id=str(uuid4()), unit=UNIT, locator=f"at-{n}", title=f"Song {n}",
                             by=None, seconds=200, played_at=ago(hours=n), last_added_by=None)
                  for n in (1, 2, 3))

    async def history(self, _unit: str, *, after: Any, limit: int) -> tuple[StoredSong, ...]:
        left = [s for s in self.songs if after is None or (s.played_at, s.id) < after]
        return tuple(left[:limit])


async def _songs(_env: dict[str, Any]) -> list[Page]:
    async def units(_person: str) -> tuple[str, ...]:
        return (UNIT,)

    async def names(_people: frozenset[str]) -> dict[str, str]:
        return {}

    played: Any = _Played()
    reads = MusicReads(store=played, member_units=units, names=names, source=played, blobs=None)

    async def fetch(cursor: str | None) -> Page:
        read = await reads.history("alice", UNIT, cursor=cursor, limit=1)
        assert read.payload is not None, read
        return read.payload.complete, read.payload.next_cursor
    return await _follow(fetch)


class _Made:
    """Three waiting drafts, in the store's order and after a place in it."""

    drafts = tuple(Draft(id=uuid4(), asker=A, said_as="Ada", source=DraftRoom("portal", A),
                         room=DraftRoom("signal", "generated-room"), text=f"Draft {n}",
                         made_at=ago(hours=n), open_until=NOW, state="waiting")
                   for n in (1, 2, 3))

    async def page(self, _askers: Any, *, before: Any, limit: int) -> tuple[Draft, ...]:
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


WALKED: dict[Key, Callable[[dict[str, Any]], Awaitable[list[Page]]]] = {
    ("files", "documents"): _documents,
    ("files", "documents", "revisions"): _revisions,
    ("files", "exports"): _exports,
    ("graph", "messages"): _messages,
    ("graph", "threads"): _threads,
    ("graph", "holdings"): _holdings,
    ("graph", "drafts"): _drafts,
    ("graph", "offers"): _offers,
    ("music", "songs"): _songs,
    ("management", "resources"): _resources,
    ("management", "statements"): _statements,
    ("management", "subjects"): _subjects,
    ("management", "people"): _people,
    ("management", "changes"): _access_changes,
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
