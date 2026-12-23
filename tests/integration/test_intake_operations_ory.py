"""Integration tests: real Postgres `SqlMemoryIntake` and claims read on Nora's public v1 API
door serving `intake` `dispute` and `forget`, with pinned Ory Keto v26.2.0 deciding access and
pinned Ory Kratos v26.2.0 deciding whether a forget's proof is fresh."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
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
from nora.domain.authentication import PersonSession, SessionProof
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
from nora.infra.ory import KratosClient, KratosPublicClient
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
from nora.people import AuthorityService, KetoGrantStore, KratosSessionAuthority
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore, FakeTopologySource
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord
from tests.infra.test_item_registration import _UNIT, _registration
from tests.integration.managed_ory import _docker, kratos_service, ory_stack
from tests.integration.test_person_caller_ory import (
    _TEST_PASSWORD,
    _create_identity_with_password,
    _mint_session,
    _reauthenticate,
    _register_binding,
    _write_test_kratos_config,
)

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
    proved = datetime.now(UTC)
    sessions.mint(token, PersonSession(
        session_id=f"sess-{person_id}", external_id=person_id, authenticated_at=proved,
        expires_at=proved + timedelta(days=1), methods=("code",),
        proofs=(SessionProof(completed_at=proved, second_factor=False),),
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
                reader = memory_wire.subject_claims(engine)
                common = {"topology": topology, "authority": authority,
                          "bindings": bindings, "sessions": sessions}
                door = build_public_door(
                    routes=public_routes(
                        **common, subject_claims=reader.read, screen=lambda _text: None,
                    ),
                    operations=public_operations(
                        **common, claims=reader, statements=statements, fresh_proof_seconds=300,
                        memory_operations=memory_wire.memory_intake(
                            engine, _registration(also=("alice", "bob"))),
                        thread_stops=memory_wire.thread_stops(engine, _registration()),
                        thread_graph=lambda _access: None,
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


# Short enough to outlast in a test, long enough for the act that follows a proof.
WINDOW = timedelta(seconds=8)  # fresh for 3 s once the 5 s clock-skew margin is taken off


@pytest.fixture(scope="module")
def kratos_urls(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[str, str]]:
    config: Path = tmp_path_factory.mktemp("kratos-cfg")
    _write_test_kratos_config(config)
    with kratos_service(config_dir=config) as kratos:
        yield kratos.public_url, kratos.admin_url


async def test_a_forget_needs_a_fresh_kratos_proof_and_a_dispute_does_not(
    clean_pg_url: str, kratos_urls: tuple[str, str],
) -> None:
    run_migrations(clean_pg_url)
    engine = create_sql_engine(clean_pg_url)
    public_url, admin_url = kratos_urls
    name = f"person_{uuid.uuid4().hex[:12]}"
    try:
        graph = SqlCognitiveGraph(engine)
        for claim_id in ("claim-1", "claim-2"):
            await _claim(graph, claim_id, name)
        async with aiohttp.ClientSession() as http:
            sessions = KratosSessionAuthority(
                public=KratosPublicClient(http, public_url), admin=KratosClient(http, admin_url))
            bindings, statements = FakeBindingStore(), FakeStatementRecord()
            kratos_id = await _create_identity_with_password(
                http, admin_url=admin_url, external_id=name, username=name)
            await _register_binding(
                bindings, person_id=name, kratos_identity_id=kratos_id, account_val=name)
            token, _ = await _mint_session(http, public_url=public_url, username=name)
            topology = FakeTopologySource(
                rooms={SCOPE_A.id: (UNIT.id, False)}, units={UNIT.id: WS.id},
                workspaces={WS.id},
            )
            authority = AuthorityService(bindings, statements, FakeGrantStore(), topology)
            view = Statement(Identity(name), Action.VIEW, ADDR_A, Effect.ALLOW, authored())
            seed = await statements.change(add=(view,), operation_id="op-seed-intake-kratos")
            assert seed.status is OutcomeStatus.COMPLETE
            assert (await authority.publish()).status is OutcomeStatus.COMPLETE
            door = build_public_door(
                routes=public_routes(bindings=bindings, sessions=sessions),
                operations=public_operations(
                    topology=topology, authority=authority, bindings=bindings,
                    sessions=sessions, statements=statements,
                    fresh_proof_seconds=WINDOW.total_seconds(),
                    claims=memory_wire.subject_claims(engine),
                    memory_operations=memory_wire.memory_intake(
                        engine, _registration(also=(name,))),
                    thread_stops=memory_wire.thread_stops(engine, _registration()),
                    thread_graph=lambda _access: None,
                ),
                metrics=Metrics(), bindings=bindings, sessions=sessions,
            )
            runner = await serve(door, 0, host="127.0.0.1")
            try:
                base = f"http://127.0.0.1:{runner.addresses[0][1]}"

                async def send(kind: str, subject: str) -> tuple[int, dict[str, object]]:
                    body = {"id": str(uuid4()), "kind": kind, "unit": _UNIT, "subject": subject}
                    async with http.post(
                        f"{base}/v1/intake/operations", json=body,
                        headers={"Authorization": f"Bearer {token}"},
                    ) as resp:
                        return resp.status, await resp.json()

                await asyncio.sleep(WINDOW.total_seconds() + 1)
                assert await send("forget", "claim-1") == (
                    403, {"error": "fresh_proof_required", "step": "sign_in",
                          "steps": ["code"]})
                assert await _count(engine, MEMORY_OPERATION) == 0
                assert await _count(engine, FORGET_REQUEST) == 0

                status, body = await send("dispute", "claim-2")
                assert status == 200 and body["outcome"] == "complete", body

                await _reauthenticate(http, public_url=public_url, token=token, body={
                    "method": "password", "identifier": name, "password": _TEST_PASSWORD})
                status, body = await send("forget", "claim-1")
                assert status == 200 and body["outcome"] == "complete", body
                assert await _count(engine, FORGET_REQUEST) == 1
            finally:
                await runner.cleanup()
    finally:
        await engine.dispose()
