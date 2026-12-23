"""Integration tests: `graph` `threads` on Nora's public v1 door, under the member authority
answered by pinned Ory Keto v26.2.0 over real Postgres at head."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import NAMESPACE_DNS, uuid4, uuid5

import aiohttp
import pytest
import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.access import IdentityAccess
from nora.agent.egress import LeakGuard, scan_reply
from nora.agent.lineage import LineagePolicy
from nora.app.api import build_public_door, public_operations, public_routes
from nora.doctrine.loader import Doctrine
from nora.domain.access_contract import (
    ANYONE,
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
)
from nora.domain.authentication import PersonSession
from nora.domain.identity import Identifier, room_handle
from nora.domain.lineage import RoomFacts, room_key
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OutcomeStatus,
    PersonLifecycle,
    room_scope_id,
)
from nora.domain.management import Scope, ScopeKind
from nora.infra.ory.keto import KetoClient
from nora.infra.sql.cognitive_graph_schema import INTENTION
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.migrations_runner import run_migrations
from nora.infra.sql.schema import MESSAGES
from nora.infra.sql.statement_record import SqlStatementRecord
from nora.memory import wire as memory_wire
from nora.memory.domain.threads import thread_address
from nora.obs.health import serve
from nora.obs.metrics import Metrics
from nora.people import AuthorityService, KetoGrantStore
from nora.testing.managed import FakeIdentityRegistry, FakeTopologySource
from nora.testing.session_authority import FakeSessionAuthority
from tests.infra.test_item_registration import _registration
from tests.integration.managed_ory import _docker, ory_stack

pytestmark = pytest.mark.integration

NOW = datetime.now(UTC)
EXPIRES = NOW + timedelta(hours=24)
CANARY = "CANARY_ORY_THREADS_6620"

WS = Scope(ScopeKind.WORKSPACE, "home")
UNIT = Scope(ScopeKind.UNIT, "family")
UNIT_OTHER = Scope(ScopeKind.UNIT, "other-unit")
ROOM_GROUP = ("signal", "room-group")
ROOM_OPEN = ("signal", "room-open")
ROOM_OTHER = ("signal", "room-other")
DM_A = str(uuid5(NAMESPACE_DNS, "threads.api.direct.alice"))
DM_B = str(uuid5(NAMESPACE_DNS, "threads.api.direct.bob"))
SCOPE_GROUP = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_GROUP))
SCOPE_OPEN = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_OPEN))
SCOPE_OTHER = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_OTHER))
ADDR_FAMILY = ResourceAddress(ResourceKind.UNIT, "family")
ADDR_GROUP = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/room-group")
ADDR_OPEN = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/room-open")
ADDR_OTHER = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/room-other")
TOKEN_A = "synthetic-keto-threads-token-a"  # noqa: S105 — synthetic test fixture
HEADERS_A = {"Authorization": f"Bearer {TOKEN_A}"}


#: The rooms the deployment's policy lists, direct rooms included, as threads place them.
_ROOMS = LineagePolicy(rooms=tuple(
    RoomFacts("signal", frozenset({ref}), unit, None, primary_id=ref)
    for ref, unit in ((ROOM_GROUP[1], UNIT.id), (ROOM_OPEN[1], UNIT.id),
                      (ROOM_OTHER[1], UNIT_OTHER.id), (DM_A, UNIT.id), (DM_B, UNIT.id))
))


def _volatile(body: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in body.items() if k not in {"when", "trace"}}


def _screen() -> Any:
    guard = LeakGuard(Doctrine((), "", "", "fixture-sha", "", 0), CANARY)
    return lambda text: scan_reply(text, content_checks=False) or guard.check(text)


class _CountingKeto(KetoGrantStore):
    """Counts the checks a read costs, and revokes A's group room on a chosen ask."""

    def __init__(self, client: KetoClient, statements: SqlStatementRecord) -> None:
        super().__init__(client)
        self._statements = statements
        self.authority: AuthorityService | None = None
        self.asks = 0
        self.questions = 0
        self.revoke_on: int | None = None

    async def ask(self, questions: Any, registry: Any) -> Any:
        self.asks += 1
        self.questions += len(questions)
        if self.revoke_on == self.asks and self.authority is not None:
            self.revoke_on = None
            await _change(self._statements, self.authority, release=(
                Statement(Identity("alice"), Action.VIEW, ADDR_GROUP, Effect.ALLOW, authored()),
            ))
        return await super().ask(questions, registry)


class _FailingDirectRooms(IdentityAccess):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.fail = False

    async def platform_ids(self, platform: str, person_id: str) -> frozenset[str]:
        if self.fail:
            raise TimeoutError("direct room lookup timed out")
        return await super().platform_ids(platform, person_id)


async def _change(statements: SqlStatementRecord, authority: AuthorityService, **change: Any):
    out = await statements.change(**change, operation_id=f"op-{uuid4().hex[:8]}")
    assert out.status is OutcomeStatus.COMPLETE
    assert (await authority.publish()).status is OutcomeStatus.COMPLETE


async def _register(bindings: SqlBindingStore, person: str, signal: str) -> None:
    out = await bindings.register(
        person=ManagedPerson(person, PersonLifecycle.ACTIVE, display_name=person.title()),
        account=ManagedAccount(
            account_id=str(uuid4()), person_id=person, platform="signal",
            identifiers=frozenset({Identifier("signal", "uuid", signal)}),
            state=AccountState.BOUND,
        ),
    )
    assert out.status is OutcomeStatus.COMPLETE


async def _intention(graph: SqlCognitiveGraph, key: str, room: str, text: str, *,
                     unit: str = UNIT.id, owed_to: str = "nora") -> None:
    await graph.create(INTENTION, {
        "id": key, "unit": unit, "kind": "intention", "basis": "committed", "state": "open",
        "exposure": "external", "writer": "fixture", "asserted_at": NOW, "form": "achieve",
        "owner": "nora", "owed_to": owed_to, "content": text, "origin_room": f"signal:{room}",
        "delivery_mode": "when_it_comes_up", "done_when_form": "predicate",
        "done_when": {"kind": "x"},
    })


async def _seed(engine: AsyncEngine) -> None:
    graph = SqlCognitiveGraph(engine)
    # One recorded line per room tells what it is: shared on `group`, direct on `dm`.
    async with engine.begin() as conn:
        for room, kind in ((ROOM_GROUP[1], "group"), (ROOM_OPEN[1], "group"),
                           (ROOM_OTHER[1], "group"), (DM_A, "dm"), (DM_B, "dm")):
            await conn.execute(sa.insert(MESSAGES).values(
                platform="signal", conversation_id=room, conversation_type=kind,
                sender_id="generated-sender", ts=int(NOW.timestamp() * 1000), body="Hello",
            ))
    await _intention(graph, "intention:group", ROOM_GROUP[1], "Group errand")
    await _intention(graph, "intention:open", ROOM_OPEN[1], "Open room errand")
    await _intention(graph, "intention:own-dm", DM_A, "My own errand")
    await _intention(graph, "intention:bob-dm", DM_B, "Bob's private errand")
    await _intention(graph, "intention:other", ROOM_OTHER[1], "Other unit errand",
                     unit=UNIT_OTHER.id)
    await _intention(graph, "intention:canary", ROOM_GROUP[1], f"Leak {CANARY}")


async def _texts(http: aiohttp.ClientSession, base: str) -> tuple[int, list[Any]]:
    async with http.get(f"{base}/v1/graph/threads?unit=family", headers=HEADERS_A) as resp:
        body = await resp.json()
        items = body["payload"]["items"] if resp.status == 200 else []
        return resp.status, sorted(item["text"] or "" for item in items)


@pytest.mark.fresh_database
async def test_graph_threads_member_authority_with_real_ory(clean_pg_url: str) -> None:
    run_migrations(clean_pg_url)
    engine = create_sql_engine(clean_pg_url)
    try:
        with ory_stack() as stack:
            bindings = SqlBindingStore(engine)
            statements = SqlStatementRecord(engine)
            sessions = FakeSessionAuthority()
            topology = FakeTopologySource(
                rooms={SCOPE_GROUP.id: (UNIT.id, False), SCOPE_OPEN.id: (UNIT.id, False),
                       SCOPE_OTHER.id: (UNIT_OTHER.id, False)},
                units={UNIT.id: WS.id, UNIT_OTHER.id: WS.id}, workspaces={WS.id},
                primary_unit=UNIT.id,
            )
            await _register(bindings, "alice", DM_A)
            await _register(bindings, "bob", DM_B)
            sessions.mint(TOKEN_A, PersonSession(
                session_id="sess-alice", external_id="alice", authenticated_at=NOW,
                expires_at=EXPIRES, methods=("code",),
            ))
            async with aiohttp.ClientSession() as http:
                keto = KetoClient(http, read_url=stack.keto_read, write_url=stack.keto_write)
                grants = _CountingKeto(keto, statements)
                authority = AuthorityService(bindings, statements, grants, topology)
                grants.authority = authority
                await _change(statements, authority, add=(
                    Statement(Identity("alice"), Action.VIEW, ADDR_GROUP, Effect.ALLOW,
                              authored()),
                    Statement(Identity("bob"), Action.VIEW, ADDR_GROUP, Effect.ALLOW,
                              authored()),
                    Statement(ANYONE, Action.VIEW, ADDR_OPEN, Effect.ALLOW, authored()),
                    Statement(Identity("alice"), Action.DIRECT, ADDR_FAMILY, Effect.ALLOW,
                              authored()),
                    Statement(Identity("bob"), Action.VIEW, ADDR_OTHER, Effect.ALLOW,
                              authored()),
                ))
                await _seed(engine)
                access = _FailingDirectRooms(
                    bindings=bindings, authority=authority, topology=topology,
                    registry=FakeIdentityRegistry(),
                )
                registration = _registration(also=("alice", "bob"))

                def graph_of(member: Any) -> Any:
                    return memory_wire.graph_query_engine(
                        engine, access, _ROOMS, viewer_access=member)

                claims = memory_wire.subject_claims(engine, access=access)
                door = build_public_door(
                    routes=public_routes(
                        bindings=bindings, sessions=sessions, topology=topology,
                        authority=authority, screen=_screen(),
                        subject_claims=claims.read, thread_graph=graph_of,
                    ),
                    operations=public_operations(
                        bindings=bindings, sessions=sessions, topology=topology,
                        authority=authority, fresh_proof_seconds=300, claims=claims,
                        statements=statements,
                        memory_operations=memory_wire.memory_intake(engine, registration),
                        thread_stops=memory_wire.thread_stops(engine, registration),
                        thread_graph=graph_of,
                    ),
                    metrics=Metrics(), bindings=bindings, sessions=sessions,
                )
                runner = await serve(door, 0, host="127.0.0.1")
                try:
                    base = f"http://127.0.0.1:{runner.addresses[0][1]}"
                    await _assert_reads(http, base, engine, bindings, grants)
                    await _assert_stop_and_room(http, base, engine)
                    await _assert_failures(http, base, statements, authority, grants, access,
                                           stack.containers[0])
                finally:
                    await runner.cleanup()
    finally:
        await engine.dispose()


async def _assert_reads(
    http: aiohttp.ClientSession, base: str, engine: AsyncEngine, bindings: SqlBindingStore,
    grants: _CountingKeto,
) -> None:
    async with http.get(f"{base}/v1/contract", headers=HEADERS_A) as resp:
        doc = await resp.json()
    assert {"/v1/graph/threads", "/v1/graph/threads/{id}"} <= set(doc["paths"])

    # A room anyone may view counts; another person's direct room and another unit do not.
    statements = 0

    def _count(*_args: Any) -> None:
        nonlocal statements
        statements += 1

    event.listen(engine.sync_engine, "before_cursor_execute", _count)
    grants.asks = grants.questions = 0
    status, texts = await _texts(http, base)
    listed = (statements, grants.asks, grants.questions)
    assert (status, texts) == (200, ["", "Group errand", "My own errand", "Open room errand"])

    statements = 0
    grants.asks = grants.questions = 0
    async with http.get(f"{base}/v1/graph/threads/{thread_address(UNIT.id, 'intention:group')}",
                        headers=HEADERS_A) as resp:
        assert resp.status == 200
        assert (await resp.json())["payload"]["text"] == "Group errand"
    detail = (statements, grants.asks, grants.questions)
    event.remove(engine.sync_engine, "before_cursor_execute", _count)
    print(f"cost list={listed} detail={detail} (statements, keto asks, keto questions)")

    # The read waits for no writer: it answers while the managed mutation lock is held.
    held, release = asyncio.Event(), asyncio.Event()

    async def _hold() -> None:
        async with bindings.mutation():
            held.set()
            await release.wait()

    task = asyncio.create_task(_hold())
    await held.wait()
    try:
        async with asyncio.timeout(10):
            assert (await _texts(http, base))[0] == 200
    finally:
        release.set()
        await task

    # Unreadable unit, unknown unit and a malformed address answer alike.
    answers = []
    for path in ("/v1/graph/threads?unit=other-unit", "/v1/graph/threads?unit=unknown",
                 f"/v1/graph/threads/{thread_address('other-unit', 'intention:other')}",
                 "/v1/graph/threads/not-an-address"):
        async with http.get(f"{base}{path}", headers=HEADERS_A) as resp:
            body = await resp.json()
            assert resp.status == 200 and body["outcome"] == "nothing_found", (path, body)
            answers.append(json.dumps({k: v for k, v in _volatile(body).items()
                                       if k != "payload"}, sort_keys=True))
    assert len(set(answers)) == 1


async def _assert_stop_and_room(
    http: aiohttp.ClientSession, base: str, engine: AsyncEngine,
) -> None:
    graph = SqlCognitiveGraph(engine)
    await _intention(graph, "intention:alices", ROOM_GROUP[1], "Remind Alice", owed_to="alice")
    await _intention(graph, "intention:bobs", ROOM_GROUP[1], "Remind Bob", owed_to="bob")

    async def listed(room: tuple[str, str]) -> tuple[str, dict[str, bool]]:
        handle = room_handle(room_key(*room))
        async with http.get(f"{base}/v1/graph/threads?unit=family&room={handle}",
                            headers=HEADERS_A) as resp:
            body = await resp.json()
        items = body["payload"]["items"] if body["payload"] else []
        return body["outcome"], {item["text"]: item["stoppable"] for item in items}

    async def stop(key: str, unit: str = UNIT.id) -> tuple[int, dict[str, Any]]:
        async with http.post(f"{base}/v1/intake/operations", headers=HEADERS_A, json={
            "id": str(uuid4()), "kind": "stop", "unit": unit,
            "subject": thread_address(unit, key),
        }) as resp:
            return resp.status, (await resp.json())["payload"]

    assert await listed(ROOM_OPEN) == ("ok", {"Open room errand": False})
    outcome, group = await listed(ROOM_GROUP)
    assert outcome == "ok" and (group["Remind Alice"], group["Remind Bob"]) == (True, False)
    # A room of another unit, another's direct room and an unknown one answer alike.
    for room in (ROOM_OTHER, ("signal", DM_B), ("signal", "room-unknown")):
        assert await listed(room) == ("nothing_found", {})

    for key, unit, reason in (("intention:bobs", UNIT.id, "owed_to_someone_else"),
                              ("intention:bob-dm", UNIT.id, "no_such_thread"),
                              ("intention:other", UNIT_OTHER.id, "no_such_thread")):
        _, record = await stop(key, unit)
        assert (record["outcome"], record["reason"]) == ("rejected", reason), key
    status, record = await stop("intention:alices")
    assert (status, record["outcome"], record["reason"]) == (200, "complete", None)
    async with http.get(f"{base}/v1/intake/operations/{record['id']}", headers=HEADERS_A) as resp:
        assert (await resp.json())["payload"] == record
    async with http.get(f"{base}/v1/graph/threads/{thread_address(UNIT.id, 'intention:alices')}",
                        headers=HEADERS_A) as resp:
        shown = (await resp.json())["payload"]
    assert (shown["state"], shown["stopped"], shown["stoppable"]) == ("settled", True, False)
    async with engine.begin() as conn:  # The failures below list what was there before.
        await conn.execute(sa.update(INTENTION).where(INTENTION.c.id == "intention:bobs").values(
            state="ended", ending="dropped", ended_at=NOW))


async def _assert_failures(
    http: aiohttp.ClientSession, base: str, statements: SqlStatementRecord,
    authority: AuthorityService, grants: _CountingKeto, access: _FailingDirectRooms,
    keto: str,
) -> None:
    # Access lost between the two questions of one read: unavailable, never the old answer.
    grants.asks, grants.revoke_on = 0, 2
    assert (await _texts(http, base))[0] == 503
    # A deny on a room removes its rows from the next read.
    assert (await _texts(http, base)) == (200, ["My own errand", "Open room errand"])
    await _change(statements, authority, add=(
        Statement(Identity("alice"), Action.VIEW, ADDR_GROUP, Effect.ALLOW, authored()),
    ))
    access.fail = True
    try:
        assert (await _texts(http, base))[0] == 503
    finally:
        access.fail = False
    _docker("stop", keto)
    assert (await _texts(http, base))[0] == 503
