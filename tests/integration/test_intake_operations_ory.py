"""Integration test: real Postgres `SqlMemoryIntake`, the claims read and pinned Ory Keto
v26.2.0 serving `intake` `dispute` and `forget` on Nora's public v1 API door."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import aiohttp
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.app.api import build_public_door, public_operations, public_routes
from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
)
from nora.domain.authentication import PersonSession
from nora.domain.identity import Identifier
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
from nora.infra.sql.cognitive_graph_schema import CLAIM, DISPUTE, FORGET_REQUEST
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.migrations_runner import run_migrations
from nora.infra.sql.schema import MEMORY_OPERATION
from nora.infra.sql.statement_record import SqlStatementRecord
from nora.memory import wire as memory_wire
from nora.obs.health import serve
from nora.obs.metrics import Metrics
from nora.people import AuthorityService, KetoGrantStore
from nora.testing.managed import FakeTopologySource
from nora.testing.session_authority import FakeSessionAuthority
from tests.infra.test_item_registration import _UNIT, _registration
from tests.integration.managed_ory import _docker, ory_stack

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
WS = Scope(ScopeKind.WORKSPACE, "home")
UNIT = Scope(ScopeKind.UNIT, _UNIT)
ROOM_A = ("signal", "room-a")
SCOPE_A = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_A))
ADDR_A = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/room-a")
TOKEN_A = "synthetic-keto-intake-a"  # noqa: S105 — synthetic test fixture
TOKEN_B = "synthetic-keto-intake-b"  # noqa: S105 — synthetic test fixture


async def _register(
    bindings: SqlBindingStore, sessions: FakeSessionAuthority, person_id: str, token: str,
) -> None:
    out = await bindings.register(
        person=ManagedPerson(
            person_id=person_id, lifecycle=PersonLifecycle.ACTIVE, display_name=person_id,
        ),
        account=ManagedAccount(
            account_id=str(uuid4()), person_id=person_id, platform="signal",
            identifiers=frozenset({Identifier("signal", "uuid", str(uuid4()))}),
            state=AccountState.BOUND,
        ),
    )
    assert out.status is OutcomeStatus.COMPLETE
    sessions.mint(token, PersonSession(
        session_id=f"sess-{person_id}", external_id=person_id, authenticated_at=NOW,
        expires_at=NOW + timedelta(days=1), methods=("code",),
    ))


async def _claim(graph: SqlCognitiveGraph, claim_id: str, about: str) -> None:
    await graph.create(CLAIM, {
        "id": claim_id, "unit": _UNIT, "kind": "claim", "basis": "inferred", "part": "fact",
        "reasoning": "told", "confidence": "high", "state": "live", "exposure": "external",
        "writer": "fixture", "origin_room": "signal:room-a", "identities": [about],
        "asserted_at": NOW, "content": {"text": f"generated {claim_id}"},
    })


async def _count(engine: AsyncEngine, table: sa.Table) -> int:
    async with engine.connect() as conn:
        return int(await conn.scalar(sa.select(sa.func.count()).select_from(table)))


async def test_intake_dispute_and_forget_with_real_keto(clean_pg_url: str) -> None:
    run_migrations(clean_pg_url)
    engine = create_sql_engine(clean_pg_url)
    try:
        with ory_stack() as stack:
            bindings, statements = SqlBindingStore(engine), SqlStatementRecord(engine)
            sessions = FakeSessionAuthority()
            topology = FakeTopologySource(
                rooms={SCOPE_A.id: (UNIT.id, False)}, units={UNIT.id: WS.id},
                workspaces={WS.id},
            )
            await _register(bindings, sessions, "alice", TOKEN_A)
            await _register(bindings, sessions, "bob", TOKEN_B)
            graph = SqlCognitiveGraph(engine)
            for claim_id, about in (("claim-1", "alice"), ("claim-2", "alice"),
                                    ("claim-3", "alice"), ("claim-bob", "bob")):
                await _claim(graph, claim_id, about)
            async with aiohttp.ClientSession() as http:
                keto = KetoClient(http, read_url=stack.keto_read, write_url=stack.keto_write)
                authority = AuthorityService(bindings, statements, KetoGrantStore(keto), topology)
                seed = await statements.change(
                    add=(
                        Statement(Identity("alice"), Action.VIEW, ADDR_A, Effect.ALLOW, authored()),
                        Statement(Identity("bob"), Action.VIEW, ADDR_A, Effect.ALLOW, authored()),
                    ),
                    operation_id="op-seed-intake-ory",
                )
                assert seed.status is OutcomeStatus.COMPLETE
                assert (await authority.publish()).status is OutcomeStatus.COMPLETE
                reader = memory_wire.subject_claims(engine).read
                common = {"topology": topology, "authority": authority}
                door = build_public_door(
                    routes=public_routes(
                        bindings=bindings, sessions=sessions, **common,
                        subject_claims=reader, screen=lambda _text: None,
                    ),
                    operations=public_operations(
                        **common, claim_sight=reader,
                        memory_operations=memory_wire.memory_intake(engine, _registration()),
                    ),
                    metrics=Metrics(), bindings=bindings, sessions=sessions,
                )
                runner = await serve(door, 0, host="127.0.0.1")
                try:
                    base = f"http://127.0.0.1:{runner.addresses[0][1]}"
                    headers = {"Authorization": f"Bearer {TOKEN_A}"}

                    async def send(kind: str, subject: str) -> tuple[int, dict[str, object]]:
                        body = {"id": str(uuid4()), "kind": kind, "unit": _UNIT,
                                "subject": subject}
                        async with http.post(
                            f"{base}/v1/intake/operations", json=body, headers=headers,
                        ) as resp:
                            return resp.status, await resp.json()

                    async def shown() -> set[str]:
                        async with http.get(
                            f"{base}/v1/graph/claims?unit={_UNIT}", headers=headers,
                        ) as resp:
                            return {i["id"] for i in (await resp.json())["payload"]["items"]}

                    assert await shown() == {"claim-1", "claim-2", "claim-3"}
                    for kind, subject in (("dispute", "claim-1"), ("forget", "claim-2")):
                        status, body = await send(kind, subject)
                        assert status == 200 and body["outcome"] == "complete", body
                    status, body = await send("dispute", "claim-bob")
                    assert body["payload"]["reason"] == "no_such_claim"  # type: ignore[index]
                    assert await shown() == {"claim-3"}
                    assert (await _count(engine, DISPUTE), await _count(engine, FORGET_REQUEST),
                            await _count(engine, MEMORY_OPERATION)) == (1, 1, 3)

                    _docker("stop", stack.containers[0])
                    status, body = await send("dispute", "claim-3")
                    assert status == 503 and body["outcome"] == "unavailable"
                    assert await _count(engine, MEMORY_OPERATION) == 3
                    assert await _count(engine, DISPUTE) == 1
                finally:
                    await runner.cleanup()
    finally:
        await engine.dispose()
