"""The documents an MCP client reads and changes (docs/design/api/clients.md «MCP»)."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID, uuid4

from nora.app.api import public_operations, public_routes
from nora.domain.access_contract import Action, Effect, Identity, Statement, authored
from nora.domain.resource_registry import unit_address
from nora.people import AuthorityService
from nora.policy import Conversation, Policy
from nora.testing.managed import FakeTopologySource
from nora.testing.session_authority import FakeSessionAuthority
from tests.web.document_readers import managed_readers
from tests.web.outside_door import LAT, LNG, OF_A_POINT, WHERE, Outside, outside
from tests.web.test_documents_operations_v1 import (
    ROOM_A,
    ROOM_B,
    SCOPE_A,
    SCOPE_B,
    UNIT,
    _rev,
    _setup_world,
)

CHAT = ("portal", "alice")
MAP = {"version": 1, "root": {"type": "Page", "props": {"title": "Trip"}, "children": [
    {"type": "Map", "props": {"places": [{"name": "Pier", "lat": LAT, "lng": LNG}],
                              "route": [[LAT, LNG]]}},
    {"type": "Markdown", "props": {"text": f"Meet at {WHERE}"}}]}}


async def _asked_outside(
    aiohttp_client: Any, *kinds: str,
) -> tuple[Outside, Any, dict[str, UUID]]:
    """An MCP client of Alice's, with a document of each kind of place."""
    _, store, bindings, statements, grants, _, _ = await _setup_world()
    topology = FakeTopologySource(
        rooms={SCOPE_A.id: (UNIT.id, False), SCOPE_B.id: (UNIT.id, False)}, units={UNIT.id},
        primary_unit=UNIT.id)
    authority = AuthorityService(bindings, statements, grants, topology)
    await statements.change(operation_id="op-direct", add=(Statement(
        Identity("alice"), Action.DIRECT, unit_address(UNIT.id), Effect.ALLOW, authored()),))
    rooms = tuple(Conversation(platform, frozenset({key}), frozenset(), primary_id=key,
                               unit=UNIT.id) for platform, key in (ROOM_A, ROOM_B))
    readers = managed_readers(
        bindings=bindings, topology=topology, authority=authority,
        policy=Policy(rooms, _primary=UNIT.id, _by_id={
            (room.platform, room.primary_id): room for room in rooms}))
    common: Any = {"documents": store, "document_readers": readers, "topology": topology,
                   "authority": authority}
    made = {}
    for name, (room, of) in {"shared": (ROOM_A, "alice"), "other": (ROOM_B, "bob"),
                             "chat": (CHAT, "alice")}.items():
        made[name] = uuid4()
        await store.create(document_id=made[name], platform=room[0], conversation_id=room[1],
                           created_by=of, revision=_rev(f"Title {name}", spec=MAP))
    own = await readers.oneself("alice")
    assert [name for name, key in made.items() if await store.get_visible(
        document_id=key, reader=own)] == ["shared", "chat"], "her own session reads both"
    door = await outside(
        aiohttp_client, "alice", kinds=kinds, operations=public_operations(**common),
        routes=public_routes(bindings=bindings, sessions=FakeSessionAuthority(), **common))
    return door, store, made


async def test_an_mcp_client_reads_the_documents_of_shared_rooms_without_their_coordinates(
    aiohttp_client: Any,
) -> None:
    client, _, made = await _asked_outside(aiohttp_client)
    assert [item["title"] for item in await client.items("/v1/files/documents")] == [
        "Title shared"]
    for path in (f"/v1/files/documents/{made['shared']}",
                 f"/v1/files/documents/{made['shared']}/revisions/1"):
        _, body = await client.get(path)
        whole = json.dumps(body)
        assert "Pier" in whole and "Meet at" in whole, path
        for word in (*OF_A_POINT, '"lat"', '"route"'):
            assert word not in whole, (path, word)
    for name in ("chat", "other"):
        for path in ("", "/revisions", "/revisions/1"):
            _, body = await client.get(f"/v1/files/documents/{made[name]}{path}")
            assert (body["outcome"], body["payload"]) == ("nothing_found", None), (name, path)


async def test_an_mcp_client_changes_only_a_document_it_reads_and_by_a_kind_it_was_granted(
    aiohttp_client: Any,
) -> None:
    client, store, made = await _asked_outside(aiohttp_client, "files.archive")
    for name in ("chat", "other"):
        _, body = await client.submit("files", "archive", subject=str(made[name]),
                                      observed_revision=1)
        assert body["outcome"] == "rejected", (name, body)
        assert (await store.get(document_id=made[name])).summary.state == "active"
    status, body = await client.submit("files", "delete", subject=str(made["shared"]),
                                        observed_revision=1)
    assert (status, body) == (404, {"error": "not_found"})
    _, body = await client.submit("files", "archive", subject=str(made["shared"]),
                                        observed_revision=1)
    assert body["outcome"] == "complete", body
    assert (await store.get(document_id=made["shared"])).summary.state == "archived"
