"""Integration tests: real Postgres `SqlDocumentStore` and pinned Ory Keto v26.2.0
serving `documents` operations on Nora's public v1 API door."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import aiohttp
import pytest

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
from nora.domain.documents import RevisionIn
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
from nora.infra.sql.documents import SqlDocumentStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.statement_record import SqlStatementRecord
from nora.obs.health import serve
from nora.obs.metrics import Metrics
from nora.people import AuthorityService, KetoGrantStore
from nora.testing.managed import FakeTopologySource
from nora.testing.session_authority import FakeSessionAuthority
from tests.integration.managed_ory import _docker, ory_stack
from tests.web.document_readers import managed_readers

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
EXPIRES = NOW + timedelta(hours=24)
SHA_1 = "a" * 64
SHA_2 = "b" * 64

UNIT = Scope(ScopeKind.UNIT, "family")
ROOM_A = ("signal", "room-a")
ROOM_B = ("signal", "room-b")
SCOPE_A = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_A))
SCOPE_B = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_B))
ADDR_A = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/room-a")
ADDR_B = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/room-b")

TOKEN_A = "synthetic-keto-doc-op-a"  # noqa: S105 — synthetic test fixture
TOKEN_B = "synthetic-keto-doc-op-b"  # noqa: S105 — synthetic test fixture
HEADERS_A = {"Authorization": f"Bearer {TOKEN_A}"}
HEADERS_B = {"Authorization": f"Bearer {TOKEN_B}"}


def _rev(title: str, *, sha: str = SHA_1) -> RevisionIn:
    return RevisionIn(
        title=title,
        spec={
            "version": 1,
            "root": {
                "type": "Page",
                "props": {"title": title},
                "children": [
                    {
                        "type": "Section",
                        "props": {"title": title},
                        "children": [{"type": "Markdown", "props": {"text": title}}],
                    },
                ],
            },
        },
        text=title,
        sha256=sha,
        media=(),
        written_by="tag:1",
    )


async def _register(
    bindings: SqlBindingStore,
    sessions: FakeSessionAuthority,
    *,
    person_id: str,
    display_name: str,
    token: str,
) -> None:
    out = await bindings.register(
        person=ManagedPerson(
            person_id=person_id,
            lifecycle=PersonLifecycle.ACTIVE,
            display_name=display_name,
        ),
        account=ManagedAccount(
            account_id=str(uuid4()),
            person_id=person_id,
            platform="signal",
            identifiers=frozenset({Identifier("signal", "uuid", f"sig-{person_id}")}),
            state=AccountState.BOUND,
        ),
    )
    assert out.status is OutcomeStatus.COMPLETE
    sessions.mint(
        token,
        PersonSession(
            session_id=f"sess-{person_id}",
            external_id=person_id,
            authenticated_at=NOW,
            expires_at=EXPIRES,
            methods=("code",),
        ),
    )


async def _exercise_operations(
    http: aiohttp.ClientSession,
    base: str,
    *,
    store: SqlDocumentStore,
    statements: SqlStatementRecord,
    authority: AuthorityService,
    keto_container: str,
) -> None:
    # Bob created doc_shared in Room A: Alice acts only via Room A's Keto grant.
    doc_shared, doc_b = uuid4(), uuid4()
    await store.create(
        document_id=doc_shared, platform=ROOM_A[0], conversation_id=ROOM_A[1],
        created_by="bob", revision=_rev("Room A v1", sha=SHA_1),
    )
    await store.add_revision(
        document_id=doc_shared, base_revision=1, revision=_rev("Room A v2", sha=SHA_2),
    )
    await store.create(
        document_id=doc_b, platform=ROOM_B[0], conversation_id=ROOM_B[1],
        created_by="bob", revision=_rev("Room B private", sha=SHA_1),
    )

    # Archive, replay idempotently, restore to active, restore rev 1 -> rev 3.
    op_arch = str(uuid4())
    async with http.post(
        f"{base}/v1/files/operations",
        json={"id": op_arch, "kind": "archive", "subject": str(doc_shared), "observed_revision": 2},
        headers=HEADERS_A,
    ) as r1:
        assert r1.status == 200
        b1 = await r1.json()
        assert b1["outcome"] == "complete" and b1["payload"]["state"] == "archived"

    async with http.post(
        f"{base}/v1/files/operations",
        json={"id": op_arch, "kind": "archive", "subject": str(doc_shared), "observed_revision": 2},
        headers=HEADERS_A,
    ) as r_dup:
        assert r_dup.status == 200 and (await r_dup.json())["payload"] == b1["payload"]

    async with http.post(
        f"{base}/v1/files/operations",
        json={"id": str(uuid4()), "kind": "restore", "subject": str(doc_shared),
              "observed_revision": 2},
        headers=HEADERS_A,
    ) as r_act:
        assert r_act.status == 200 and (await r_act.json())["payload"]["state"] == "active"

    async with http.post(
        f"{base}/v1/files/operations",
        json={"id": str(uuid4()), "kind": "restore", "subject": str(doc_shared),
              "observed_revision": 2, "revision": 1},
        headers=HEADERS_A,
    ) as r_rev:
        b_rev = await r_rev.json()
        assert r_rev.status == 200 and b_rev["outcome"] == "complete"
        assert b_rev["payload"]["revision"] == 3

    # Alice cannot change Bob's Room B document.
    async with http.post(
        f"{base}/v1/files/operations",
        json={"id": str(uuid4()), "kind": "delete", "subject": str(doc_b), "observed_revision": 1},
        headers=HEADERS_A,
    ) as r_forbid:
        b_forbid = await r_forbid.json()
        assert r_forbid.status == 200 and b_forbid["outcome"] == "rejected"
        assert b_forbid["payload"]["reason"] == "no_such_document"
    assert (await store.get(document_id=doc_b)).summary.state == "active"

    # Deny Alice on Room A in real Keto: next operation rejected, earlier record still readable.
    deny_out = await statements.change(
        add=(Statement(Identity("alice"), Action.VIEW, ADDR_A, Effect.DENY, authored()),),
        operation_id="op-deny-alice-room-a",
    )
    assert deny_out.status is OutcomeStatus.COMPLETE
    assert (await authority.publish()).status is OutcomeStatus.COMPLETE

    async with http.post(
        f"{base}/v1/files/operations",
        json={"id": str(uuid4()), "kind": "archive", "subject": str(doc_shared),
              "observed_revision": 3},
        headers=HEADERS_A,
    ) as r_revoked:
        b_revoked = await r_revoked.json()
        assert r_revoked.status == 200 and b_revoked["outcome"] == "rejected"
        assert b_revoked["payload"]["reason"] == "no_such_document"

    # Stop Keto: operations fail closed 503 unavailable with no record; read-back still works.
    _docker("stop", keto_container)
    outage_op = str(uuid4())
    async with http.post(
        f"{base}/v1/files/operations",
        json={"id": outage_op, "kind": "archive", "subject": str(doc_b), "observed_revision": 1},
        headers=HEADERS_B,
    ) as r_503:
        b_503 = await r_503.json()
        assert r_503.status == 503 and b_503["outcome"] == "unavailable"
    assert (await store.get(document_id=doc_b)).summary.state == "active"
    async with http.get(f"{base}/v1/files/operations/{outage_op}", headers=HEADERS_B) as r_no:
        assert (await r_no.json())["outcome"] == "nothing_found"

    async with http.get(f"{base}/v1/files/operations/{op_arch}", headers=HEADERS_A) as r_own:
        b_own = await r_own.json()
        assert r_own.status == 200 and b_own["outcome"] == "ok"
        assert b_own["payload"] == b1["payload"]


async def test_documents_operations_lifecycle_revocation_and_keto_outage(
    clean_pg_url: str,
) -> None:
    engine = create_sql_engine(clean_pg_url)
    try:
        with ory_stack() as stack:
            bindings = SqlBindingStore(engine)
            statements = SqlStatementRecord(engine)
            store = SqlDocumentStore(engine)
            sessions = FakeSessionAuthority()
            topology = FakeTopologySource(
                rooms={SCOPE_A.id: (UNIT.id, False), SCOPE_B.id: (UNIT.id, False)},
                units={UNIT.id},
            )
            await _register(
                bindings, sessions, person_id="alice", display_name="Alice", token=TOKEN_A,
            )
            await _register(
                bindings, sessions, person_id="bob", display_name="Bob", token=TOKEN_B,
            )
            async with aiohttp.ClientSession() as http:
                keto = KetoClient(http, read_url=stack.keto_read, write_url=stack.keto_write)
                authority = AuthorityService(bindings, statements, KetoGrantStore(keto), topology)
                seed = await statements.change(
                    add=(
                        Statement(Identity("alice"), Action.VIEW, ADDR_A, Effect.ALLOW, authored()),
                        Statement(Identity("bob"), Action.VIEW, ADDR_B, Effect.ALLOW, authored()),
                    ),
                    operation_id="op-seed-doc-ops-ory",
                )
                assert seed.status is OutcomeStatus.COMPLETE
                assert (await authority.publish()).status is OutcomeStatus.COMPLETE

                readers = managed_readers(
                    (ROOM_A, ROOM_B), bindings=bindings, topology=topology,
                    authority=authority, unit=UNIT.id)
                door = build_public_door(
                    routes=public_routes(
                        bindings=bindings,
                        sessions=sessions,
                        documents=store,
                        document_readers=readers,
                        topology=topology,
                        authority=authority,
                    ),
                    operations=public_operations(
                        documents=store,
                        document_readers=readers,
                        topology=topology,
                        authority=authority,
                    ),
                    metrics=Metrics(),
                    bindings=bindings,
                    sessions=sessions,
                )
                runner = await serve(door, 0, host="127.0.0.1")
                try:
                    base = f"http://127.0.0.1:{runner.addresses[0][1]}"
                    await _exercise_operations(
                        http,
                        base,
                        store=store,
                        statements=statements,
                        authority=authority,
                        keto_container=stack.containers[0],
                    )
                finally:
                    await runner.cleanup()
    finally:
        await engine.dispose()
