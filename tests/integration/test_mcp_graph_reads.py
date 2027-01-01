"""What an MCP client reads of the graph and may change in it, over real Postgres: the same rows
its person's own session is shown, less all that is of a private chat, of where somebody was, of
what was done, and of what has ended (docs/design/api/clients.md «MCP»)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from uuid import NAMESPACE_DNS, uuid5

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.app.api import public_operations, public_routes
from nora.domain.access_contract import ANYONE, Action, Effect, Identity, Statement, authored
from nora.domain.api import Caller, CallerKind
from nora.domain.lineage import PORTAL, ROW, Lineage, room_key, unresolved
from nora.infra.sql.cognitive_graph_schema import INTENTION
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.statement_record import SqlStatementRecord
from nora.memory import wire as memory_wire
from nora.memory.domain.threads import thread_address
from nora.people import AuthorityService
from nora.testing.managed import FakeTopologySource
from nora.testing.session_authority import FakeSessionAuthority
from nora.web.v1 import build_door
from tests.infra.test_item_registration import _registration
from tests.integration.record_access import WatchedRecord
from tests.integration.test_graph_claims_api import _seed_claim, _seed_edge, _seed_message
from tests.integration.test_graph_threads_api import (
    ADDR_FAMILY,
    ADDR_GROUP,
    ADDR_OPEN,
    NOW,
    ROOM_GROUP,
    ROOM_OPEN,
    SCOPE_GROUP,
    SCOPE_OPEN,
    UNIT,
    _change,
    _register,
    _rooms,
    _screen,
)
from tests.web.outside_door import HEADERS, OF_A_POINT, WHERE, Outside, outside

pytestmark = pytest.mark.integration

GROUP, OWN_CHAT = room_key(*ROOM_GROUP), f"{PORTAL}:alice"
KINDS = ("intake.stop", "intake.dispute")
#: Words of the rows that no MCP client is told, by what keeps each inside.
INSIDE = {
    "own chat": "Own chat words", "from own chat": "Derived words", "place": "Location words",
    "ended": "Ended words", "bob's chat": "Bobs words"}
#: What the group's intention said before it was revised.
BEFORE = "Meet on another day"
#: And by their ids, which a list of holdings gives without their words.
WITHHELD = tuple(f'"{one}"' for one in (
    "intention:own-chat", "intention:derived", "intention:place", "intention:ended",
    "intention:bobs", "c-own-chat", "c-derived", "c-place", "said-in-private"))


async def _intention(graph: SqlCognitiveGraph, key: str, text: str, room: str = GROUP,
                     **changed: Any) -> None:
    await graph.create(INTENTION, {
        "id": f"intention:{key}", "unit": UNIT.id, "kind": "intention", "basis": "committed",
        "state": "open", "exposure": "external", "writer": "fixture", "asserted_at": NOW,
        "form": "achieve", "owner": "nora", "owed_to": "alice", "content": text,
        "origin_room": room, "delivery_mode": "when_it_comes_up", "done_when_form": "predicate",
        "done_when": {"kind": "x"}, **changed})


async def _seed(engine: Any) -> None:
    graph = SqlCognitiveGraph(engine)
    derived = {"lineage": Lineage.of({ROW: (unresolved(OWN_CHAT),)}).to_json()}
    await _intention(graph, "group-was", BEFORE, state="superseded")
    await _intention(graph, "group", f"Meet at {WHERE}", replaces="intention:group-was")
    await _intention(graph, "own-chat", INSIDE["own chat"], OWN_CHAT)
    await _intention(graph, "derived", INSIDE["from own chat"], **derived)
    await _intention(graph, "place", INSIDE["place"], exposure="location")
    await _intention(graph, "ended", INSIDE["ended"])
    await _intention(graph, "bobs", INSIDE["bob's chat"], f"{PORTAL}:bob")
    async with engine.begin() as conn:
        await conn.execute(sa.update(INTENTION).where(
            INTENTION.c.id == "intention:ended").values(
                state="ended", ending="dropped", ended_at=NOW))
    await _seed_message(engine, graph_id="said", unit=UNIT.id, room=ROOM_GROUP[1], dm=False,
                        person="bob", body=f"Alice is at {WHERE}")
    await _seed_message(engine, graph_id="said-in-private", unit=UNIT.id,
                        room=str(uuid5(NAMESPACE_DNS, "generated.chat")), dm=True,
                        person="alice", body=INSIDE["own chat"])
    of_group = {"unit": UNIT.id, "origin_room": GROUP}
    await _seed_claim(graph, graph_id="c-group", text=f"Lives by {WHERE}", **of_group)
    for source in ("c-group", "intention:group-was"):
        await _seed_edge(engine, src=source, dst="said", edge_type="cites", unit=UNIT.id)
    await _seed_edge(engine, src="c-group", dst="said-in-private", edge_type="cites", unit=UNIT.id)
    await _seed_claim(graph, graph_id="c-own-chat", text=INSIDE["own chat"], unit=UNIT.id,
                      origin_room=OWN_CHAT)
    await _seed_claim(graph, graph_id="c-derived", text=INSIDE["from own chat"], **of_group,
                      **derived)
    await _seed_claim(graph, graph_id="c-place", text=INSIDE["place"], exposure="location",
                      **of_group)


async def _seed_situations(engine: Any) -> None:
    graph = SqlCognitiveGraph(engine)
    derived = {"lineage": Lineage.of({ROW: (unresolved(OWN_CHAT),)}).to_json()}
    of_group = {"unit": UNIT.id, "origin_room": GROUP}
    for key, more in (("group", {}), ("own-chat", {"origin_room": OWN_CHAT}), ("derived", derived),
                      ("place", {"exposure": "location"})):
        await _seed_claim(graph, graph_id=f"s-{key}", part="situation", sort="ongoing",
                          text=f"The lantern stands at {WHERE}", **{**of_group, **more})
    for target in ("said", "said-in-private"):
        await _seed_edge(engine, src="s-group", dst=target, edge_type="cites", unit=UNIT.id)
    for plan in ("group", "own-chat", "ended"):
        await _seed_edge(engine, src=f"intention:{plan}", dst="s-group", edge_type="rests_on",
                         unit=UNIT.id)


@dataclass
class World:
    own: Any  # the person's own session
    mcp: Outside
    engine: Any

    async def person(self, path: str) -> Any:
        async with self.own.get(path, headers=HEADERS) as resp:
            assert resp.status == 200, await resp.text()
            return await resp.json()


@pytest.fixture
async def world(clean_pg_url: str, aiohttp_client: Any) -> AsyncIterator[World]:
    engine = create_sql_engine(clean_pg_url)
    try:
        bindings, statements = SqlBindingStore(engine), SqlStatementRecord(engine)
        topology = FakeTopologySource(
            rooms={SCOPE_GROUP.id: (UNIT.id, False), SCOPE_OPEN.id: (UNIT.id, False)},
            units={UNIT.id}, primary_unit=UNIT.id)
        for person in ("alice", "bob"):
            await _register(bindings, person, str(uuid5(NAMESPACE_DNS, f"mcp.graph.{person}")))
        authority = AuthorityService(bindings, statements, WatchedRecord(engine), topology)
        await _change(statements, authority, add=(
            Statement(Identity("alice"), Action.VIEW, ADDR_GROUP, Effect.ALLOW, authored()),
            Statement(Identity("alice"), Action.DIRECT, ADDR_FAMILY, Effect.ALLOW, authored()),
            Statement(ANYONE, Action.VIEW, ADDR_OPEN, Effect.ALLOW, authored())))
        await _seed(engine)
        access = IdentityAccess(bindings=bindings, authority=authority, topology=topology)
        registration = _registration(also=("alice", "bob"))

        def graph_of(member: Any) -> Any:
            return memory_wire.graph_query_engine(
                engine, access, _rooms(access), viewer_access=member)

        claims, sessions = memory_wire.subject_claims(
            engine, access, _rooms(access)), FakeSessionAuthority()
        common: Any = {"bindings": bindings, "sessions": sessions, "topology": topology,
                       "authority": authority}
        routes = public_routes(
            **common, screen=_screen(), subject_claims=claims.read, thread_graph=graph_of,
            room_label=lambda _platform, room: f"Name of {room}")
        operations = public_operations(
            **common, fresh_proof_seconds=300, claims=claims, statements=statements,
            memory_operations=memory_wire.memory_intake(engine, registration),
            thread_stops=memory_wire.thread_stops(engine, registration), thread_graph=graph_of)

        async def identify(_token: str) -> Any:
            return own_session

        own_session = Caller(CallerKind.PERSON, person_id="alice")
        own = await aiohttp_client(build_door(
            routes=routes, operations=operations, identify=identify, record=lambda *_: None,
            trace_id=lambda: None))
        yield World(own, await outside(
            aiohttp_client, "alice", routes=routes, operations=operations, kinds=KINDS), engine)
    finally:
        await engine.dispose()


async def test_every_list_of_the_graph_leaves_out_what_may_not_leave(world: World) -> None:
    for collection, kept, own in (("threads", "Meet at", INSIDE["own chat"]),
                                  ("claims", "Lives by", INSIDE["own chat"]),
                                  ("holdings", "c-group", "intention:derived")):
        path = f"/v1/graph/{collection}?unit={UNIT.id}"
        shown = json.dumps(await world.person(path))
        assert own in shown, f"{collection}: the person reads it"
        told = json.dumps(await world.mcp.items(path))
        assert kept in told and own not in told, collection
        for why, words in INSIDE.items():
            assert words not in told, (collection, why)
        assert not [one for one in WITHHELD if one in told], collection
        assert not [part for part in OF_A_POINT if part in told], collection
    # What was said in private is not among what a claim rests on.
    [claim] = await world.mcp.items(f"/v1/graph/claims?unit={UNIT.id}")
    assert [source["text"] for source in claim["sources"]] == ["Alice is at [location withheld]"]


async def test_situations_leave_out_what_may_not_leave_in_the_list_and_in_a_query(
    world: World,
) -> None:
    await _seed_situations(world.engine)
    path = f"/v1/graph/situations?unit={UNIT.id}"

    async def asked(client: Any, **body: Any) -> Any:
        async with client.post("/v1/graph/queries", headers=HEADERS, json={
                "collection": "situations", "unit": UNIT.id, **body}) as resp:
            assert resp.status == 200, await resp.text()
            return (await resp.json())["payload"]["items"]

    for own, told in (
            ((await world.person(path))["payload"]["items"], await world.mcp.items(path)),
            *[(await asked(world.own, **body), await asked(world.mcp._client, **body))
              for body in ({"words": "lantern"}, {"about": "alice"})]):
        kept = {item["id"]: item for item in own}
        assert set(kept) == {"s-group", "s-own-chat", "s-derived", "s-place"}
        assert {one["id"] for one in kept["s-group"]["intentions"]} == {
            "intention:group", "intention:own-chat"}
        [item] = told
        assert (item["id"], item["evidence"], [one["id"] for one in item["intentions"]]) == (
            "s-group", ["said"], ["intention:group"])
        whole = json.dumps(told)
        assert not [part for part in (*OF_A_POINT, *INSIDE.values(), *WITHHELD) if part in whole]
    for key in ("s-own-chat", "s-derived", "s-place", "c-group"):
        _, body = await world.mcp.get(f"/v1/graph/situations/{key}")
        assert (body["outcome"], body["payload"]) == ("nothing_found", None), key


async def test_one_thread_or_holding_that_may_not_leave_is_as_one_that_is_not_there(
    world: World,
) -> None:
    unknown = thread_address(UNIT.id, "intention:never")
    _, missing = await world.mcp.get(f"/v1/graph/threads/{unknown}")
    assert missing["outcome"] == "nothing_found"
    for key in ("own-chat", "derived", "place", "ended", "bobs"):
        address = thread_address(UNIT.id, f"intention:{key}")
        _, body = await world.mcp.get(f"/v1/graph/threads/{address}")
        assert {**body, "when": None, "trace": None} == {
            **missing, "when": None, "trace": None}, key
    _, body = await world.mcp.get(
        f"/v1/graph/threads/{thread_address(UNIT.id, 'intention:group')}")
    assert (body["outcome"], {"changed_by", "ending", "happened", "stopped", "picture"}
            & set(body["payload"])) == ("ok", set())
    held = {item["id"] for item in (await world.person(
        f"/v1/graph/holdings?unit={UNIT.id}"))["payload"]["items"]}
    told = {item["id"] for item in await world.mcp.items(f"/v1/graph/holdings?unit={UNIT.id}")}
    assert told < held
    for one in held - told:
        _, body = await world.mcp.get(f"/v1/graph/holdings/{one}")
        assert (body["outcome"], body["payload"]) == ("nothing_found", None), one


async def test_a_client_is_not_told_what_a_row_said_before(world: World) -> None:
    listed = f"/v1/graph/holdings?unit={UNIT.id}&ids=intention:group"
    alone = "/v1/graph/holdings/intention:group"
    [own] = (await world.person(listed))["payload"]["items"]
    assert own["before"]["text"] == BEFORE == (
        await world.person(alone))["payload"]["before"]["text"]
    [told] = await world.mcp.items(listed)
    _, body = await world.mcp.get(alone)
    for row in (told, body["payload"]):
        assert row["text"].startswith("Meet at") and not {"before", "written_at"} & set(row)
        assert BEFORE not in json.dumps(row)


async def test_a_client_changes_only_what_it_may_read(world: World) -> None:
    for key in ("own-chat", "derived", "place"):
        _, body = await world.mcp.submit("intake", "stop", unit=UNIT.id, subject=thread_address(
            UNIT.id, f"intention:{key}"))
        assert (body["outcome"], body["payload"]["reason"]) == ("rejected", "no_such_thread"), key
    for claim in ("c-own-chat", "c-derived", "c-place", "c-never"):
        _, body = await world.mcp.submit("intake", "dispute", unit=UNIT.id, subject=claim)
        assert body["outcome"] == "rejected", (claim, body)
    _, body = await world.mcp.submit("intake", "stop", unit=UNIT.id, subject=thread_address(
        UNIT.id, "intention:group"))
    assert body["outcome"] == "complete", body
    _, body = await world.mcp.submit("intake", "dispute", unit=UNIT.id, subject="c-group")
    assert body["outcome"] == "complete", body


async def test_the_rooms_a_client_is_told_are_the_shared_ones_its_person_may_view(
    world: World,
) -> None:
    rooms = await world.mcp.items("/v1/graph/rooms")
    assert {(room["name"], room["platform"], room["unit"]) for room in rooms} == {
        (f"Name of {ref}", "signal", UNIT.id) for _, ref in (ROOM_GROUP, ROOM_OPEN)}
    [group] = [room for room in rooms if room["name"] == f"Name of {ROOM_GROUP[1]}"]
    # Its id is the one the other reads take.
    path = f"/v1/graph/threads?unit={UNIT.id}&room={group['id']}"
    assert len(await world.mcp.items(path)) == 1
    _, body = await world.mcp.get("/v1/graph/rooms/never")
    assert body["outcome"] == "nothing_found"
