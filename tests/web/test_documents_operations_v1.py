"""Web tests for `POST /v1/files/operations` and `GET /v1/files/operations/{id}`."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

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
from nora.domain.api import OPERATION_OUTCOMES, SESSION_COOKIE_NAME
from nora.domain.authentication import PersonSession
from nora.domain.documents import DocumentCommitUncertainError, RevisionIn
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
from nora.obs.metrics import Metrics
from nora.people import AuthorityService
from nora.testing import FakeDocumentStore
from nora.testing.grant_store import FakeGrantStore, fake_access, taken_back
from nora.testing.managed import FakeBindingStore, FakeTopologySource
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord
from tests.web.document_readers import managed_readers
from tests.web.outside_door import LAT, LNG, OF_A_POINT, WHERE, Outside, outside

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
EXPIRES = NOW + timedelta(hours=24)
SHA_1 = "1" * 64
SHA_2 = "2" * 64
PORTAL_ORIGIN = "https://portal.example"

UNIT = Scope(ScopeKind.UNIT, "family")
ROOM_A = ("signal", "room-a")
ROOM_B = ("signal", "room-b")
SCOPE_A = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_A))
SCOPE_B = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_B))
ADDR_A = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/room-a")
ADDR_B = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/room-b")

TOKEN_A = "synthetic-doc-op-token-a-001"  # noqa: S105 — synthetic test fixture
TOKEN_B = "synthetic-doc-op-token-b-001"  # noqa: S105 — synthetic test fixture
HEADERS_A = {"Authorization": f"Bearer {TOKEN_A}"}
HEADERS_B = {"Authorization": f"Bearer {TOKEN_B}"}


def _spec(title: str) -> dict[str, Any]:
    return {
        "version": 1,
        "root": {
            "type": "Page",
            "props": {"title": title},
            "children": [
                {
                    "type": "Section",
                    "props": {"title": title},
                    "children": [{"type": "Markdown", "props": {"text": f"body of {title}"}}],
                },
            ],
        },
    }


def _rev(title: str, *, sha: str = SHA_1, spec: dict[str, Any] | None = None) -> RevisionIn:
    return RevisionIn(
        title=title,
        spec=spec if spec is not None else _spec(title),
        text=title,
        sha256=sha,
        media=(),
        written_by="tag:1",
    )


def _strip_volatile(body: dict[str, Any]) -> dict[str, Any]:
    cleaned = {k: v for k, v in body.items() if k not in {"when", "trace"}}
    if isinstance(cleaned.get("payload"), dict):
        cleaned["payload"] = {
            k: v
            for k, v in cleaned["payload"].items()
            if k not in {"id", "subject", "recorded_at"}
        }
    return cleaned


async def _register(
    bindings: FakeBindingStore,
    sessions: FakeSessionAuthority,
    *,
    person_id: str,
    display_name: str,
    token: str,
) -> None:
    await bindings.register(
        person=ManagedPerson(
            person_id=person_id,
            lifecycle=PersonLifecycle.ACTIVE,
            display_name=display_name,
        ),
        account=ManagedAccount(
            account_id=f"acct-{person_id}",
            person_id=person_id,
            platform="signal",
            identifiers=frozenset({Identifier("signal", "uuid", f"sig-{person_id}")}),
            state=AccountState.BOUND,
        ),
    )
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


async def _setup_world(
    *,
    grant_store: FakeGrantStore | None = None,
    portal_origin: str | None = PORTAL_ORIGIN,
    metrics: Metrics | None = None,
) -> tuple[Any, ...]:
    bindings = FakeBindingStore()
    sessions = FakeSessionAuthority()
    grants = grant_store or fake_access()[1]
    statements = grants.statements
    assert isinstance(statements, FakeStatementRecord)
    topology = FakeTopologySource(
        rooms={SCOPE_A.id: (UNIT.id, False), SCOPE_B.id: (UNIT.id, False)},
        units={UNIT.id},
    )
    authority = AuthorityService(bindings, statements, grants, topology)
    store = FakeDocumentStore()
    await _register(bindings, sessions, person_id="alice", display_name="Alice", token=TOKEN_A)
    await _register(bindings, sessions, person_id="bob", display_name="Bob", token=TOKEN_B)
    await bindings.set_membership(person_id="alice", scope=SCOPE_A, member=True, source="authored")
    await bindings.set_membership(person_id="bob", scope=SCOPE_B, member=True, source="authored")
    out = await statements.change(
        add=(
            Statement(Identity("alice"), Action.VIEW, ADDR_A, Effect.ALLOW, authored()),
            Statement(Identity("bob"), Action.VIEW, ADDR_B, Effect.ALLOW, authored()),
        ),
        operation_id="op-seed-doc-ops",
    )
    assert out.status is OutcomeStatus.COMPLETE
    readers = managed_readers(
        (ROOM_A, ROOM_B), bindings=bindings, topology=topology, authority=authority, unit=UNIT.id)
    door_metrics = metrics if metrics is not None else Metrics()
    app = build_public_door(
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
        metrics=door_metrics,
        bindings=bindings,
        sessions=sessions,
        portal_origin=portal_origin,
    )
    return app, store, bindings, statements, grants, authority, door_metrics


async def test_contract_document_lists_operations_and_malformed_requests_record_nothing(
    aiohttp_client: Any,
) -> None:
    app, store, *_ = await _setup_world()
    client = await aiohttp_client(app)

    resp = await client.get("/v1/contract", headers=HEADERS_A)
    assert resp.status == 200
    doc = await resp.json()

    router_pairs = {
        (route.method.lower(), route.resource.canonical)
        for route in app.router.routes()
        if route.method != "HEAD" and route.resource is not None
    }
    doc_pairs = {
        (method.lower(), path)
        for path, methods in doc["paths"].items()
        for method in methods
    }
    assert doc_pairs == router_pairs
    assert ("post", "/v1/files/operations") in doc_pairs
    assert ("get", "/v1/files/operations/{id}") in doc_pairs

    post_op = doc["paths"]["/v1/files/operations"]["post"]
    assert post_op["x-nora-operation-kinds"] == [
        "archive", "delete", "restore", "publish", "revise",
    ]
    assert post_op["x-nora-outcomes"] == list(OPERATION_OUTCOMES)

    valid_id, valid_doc = str(uuid4()), str(uuid4())
    for bad in (
        b"{not json",
        b"[]",
        json.dumps({"id": "bad-uuid", "kind": "archive", "subject": valid_doc,
                    "observed_revision": 1}).encode(),
        json.dumps({"id": valid_id, "kind": "purge", "subject": valid_doc,
                    "observed_revision": 1}).encode(),
        json.dumps({"id": valid_id, "kind": "archive", "subject": valid_doc,
                    "observed_revision": True}).encode(),
        json.dumps({"id": valid_id, "kind": "archive", "subject": valid_doc,
                    "observed_revision": "1"}).encode(),
        json.dumps({"id": valid_id, "kind": "archive", "subject": valid_doc,
                    "observed_revision": 0}).encode(),
        json.dumps({"id": valid_id, "kind": "archive", "subject": valid_doc,
                    "observed_revision": 1, "extra": 1}).encode(),
        json.dumps({"id": valid_id, "kind": "restore", "subject": valid_doc,
                    "observed_revision": 1, "revision": 0}).encode(),
    ):
        r = await client.post("/v1/files/operations", data=bad, headers=HEADERS_A)
        assert r.status == 400, bad

    too_big = await client.post(
        "/v1/files/operations", data=b"{" + b" " * 5000 + b"}", headers=HEADERS_A,
    )
    assert too_big.status == 413
    assert store._operations == {}


async def test_archive_restore_active_restore_revision_and_delete_complete_and_read_back(
    aiohttp_client: Any,
) -> None:
    metrics = Metrics()
    app, store, *_ = await _setup_world(metrics=metrics)
    client = await aiohttp_client(app)

    doc_id = uuid4()
    await store.create(
        document_id=doc_id, platform=ROOM_A[0], conversation_id=ROOM_A[1],
        created_by="alice", revision=_rev("Secret Title v1", sha=SHA_1),
    )
    await store.add_revision(
        document_id=doc_id, base_revision=1, revision=_rev("Secret Title v2", sha=SHA_2),
    )

    # 1. Archive -> archived, read back matches and carries no title/spec.
    op_arch = str(uuid4())
    r_arch = await client.post(
        "/v1/files/operations",
        json={"id": op_arch, "kind": "archive", "subject": str(doc_id), "observed_revision": 2},
        headers=HEADERS_A,
    )
    assert r_arch.status == 200
    b_arch = await r_arch.json()
    assert b_arch["outcome"] == "complete"
    assert b_arch["payload"]["state"] == "archived" and b_arch["payload"]["revision"] == 2
    assert "Secret Title" not in json.dumps(b_arch)

    read_arch = await client.get(f"/v1/files/operations/{op_arch}", headers=HEADERS_A)
    assert read_arch.status == 200
    b_read = await read_arch.json()
    assert b_read["outcome"] == "ok" and b_read["payload"] == b_arch["payload"]

    # Archiving an already-archived doc completes with no new state row.
    states_before = len(store._states[doc_id])
    op_arch_again = str(uuid4())
    r_again = await client.post(
        "/v1/files/operations",
        json={"id": op_arch_again, "kind": "archive", "subject": str(doc_id),
              "observed_revision": 2},
        headers=HEADERS_A,
    )
    assert r_again.status == 200 and (await r_again.json())["outcome"] == "complete"
    assert len(store._states[doc_id]) == states_before

    # 2. Restore without revision -> active again.
    op_unarch = str(uuid4())
    r_unarch = await client.post(
        "/v1/files/operations",
        json={"id": op_unarch, "kind": "restore", "subject": str(doc_id), "observed_revision": 2},
        headers=HEADERS_A,
    )
    assert r_unarch.status == 200
    b_unarch = await r_unarch.json()
    assert b_unarch["outcome"] == "complete"
    assert b_unarch["payload"]["state"] == "active" and b_unarch["payload"]["revision"] == 2

    # 3. Restore with revision=1 -> publishes revision 3 authored by portal:alice ("person").
    op_rev = str(uuid4())
    r_rev = await client.post(
        "/v1/files/operations",
        json={
            "id": op_rev, "kind": "restore", "subject": str(doc_id),
            "observed_revision": 2, "revision": 1,
        },
        headers=HEADERS_A,
    )
    assert r_rev.status == 200
    b_rev = await r_rev.json()
    assert b_rev["outcome"] == "complete"
    assert b_rev["payload"]["revision"] == 3 and b_rev["payload"]["state"] == "active"
    saved_rev3 = await store.revision(document_id=doc_id, revision=3)
    assert saved_rev3 is not None and saved_rev3.written_by == "portal:alice"
    assert saved_rev3.title == "Secret Title v1"
    revs_api = await (
        await client.get(f"/v1/files/documents/{doc_id}/revisions", headers=HEADERS_A)
    ).json()
    assert revs_api["payload"]["items"][0]["author"] == "person"

    # 4. Delete -> deleted; cannot be restored via API afterwards.
    op_del = str(uuid4())
    r_del = await client.post(
        "/v1/files/operations",
        json={"id": op_del, "kind": "delete", "subject": str(doc_id), "observed_revision": 3},
        headers=HEADERS_A,
    )
    assert r_del.status == 200
    b_del = await r_del.json()
    assert b_del["outcome"] == "complete" and b_del["payload"]["state"] == "deleted"

    r_after_del = await client.post(
        "/v1/files/operations",
        json={"id": str(uuid4()), "kind": "restore", "subject": str(doc_id),
              "observed_revision": 3},
        headers=HEADERS_A,
    )
    b_after_del = await r_after_del.json()
    assert r_after_del.status == 200 and b_after_del["outcome"] == "rejected"
    assert b_after_del["payload"]["reason"] == "no_such_document"

    assert 'nora_api_operations_total{contract="files",kind="archive",outcome="complete"}' in (
        metrics.render()
    )


async def test_idempotency_conflict_and_per_actor_isolation(aiohttp_client: Any) -> None:
    app, store, *_ = await _setup_world()
    client = await aiohttp_client(app)

    doc_a, doc_b = uuid4(), uuid4()
    await store.create(
        document_id=doc_a, platform=ROOM_A[0], conversation_id=ROOM_A[1],
        created_by="alice", revision=_rev("Alice v1", sha=SHA_1),
    )
    await store.add_revision(
        document_id=doc_a, base_revision=1, revision=_rev("Alice v2", sha=SHA_2),
    )
    await store.create(
        document_id=doc_b, platform=ROOM_B[0], conversation_id=ROOM_B[1],
        created_by="bob", revision=_rev("Bob v1", sha=SHA_1),
    )

    shared_op_id = str(uuid4())
    body_rev = {
        "id": shared_op_id, "kind": "restore", "subject": str(doc_a),
        "observed_revision": 2, "revision": 1,
    }
    first = await client.post("/v1/files/operations", json=body_rev, headers=HEADERS_A)
    second = await client.post("/v1/files/operations", json=body_rev, headers=HEADERS_A)
    assert first.status == second.status == 200
    b1, b2 = await first.json(), await second.json()
    assert b1["outcome"] == b2["outcome"] == "complete"
    assert b1["payload"] == b2["payload"]
    assert len(await store.history(document_id=doc_a)) == 3

    # Same id with another effect -> rejected operation_conflict, nothing changed, original kept.
    conflict = await client.post(
        "/v1/files/operations",
        json={"id": shared_op_id, "kind": "delete", "subject": str(doc_a), "observed_revision": 3},
        headers=HEADERS_A,
    )
    b_conf = await conflict.json()
    assert conflict.status == 200 and b_conf["outcome"] == "rejected"
    assert b_conf["payload"]["reason"] == "operation_conflict"
    assert (await store.get(document_id=doc_a)).summary.state == "active"
    saved = await (await client.get(f"/v1/files/operations/{shared_op_id}",
                                    headers=HEADERS_A)).json()
    assert saved["payload"] == b1["payload"]

    # Bob cannot read Alice's operation id before he uses it, and can use the same id independently.
    bob_miss = await (await client.get(f"/v1/files/operations/{shared_op_id}",
                                       headers=HEADERS_B)).json()
    assert bob_miss["outcome"] == "nothing_found" and bob_miss["payload"] is None

    bob_arch = await client.post(
        "/v1/files/operations",
        json={"id": shared_op_id, "kind": "archive", "subject": str(doc_b), "observed_revision": 1},
        headers=HEADERS_B,
    )
    b_bob = await bob_arch.json()
    assert bob_arch.status == 200 and b_bob["outcome"] == "complete"
    assert b_bob["payload"]["kind"] == "archive" and b_bob["payload"]["subject"] == str(doc_b)
    alice_still = await (await client.get(f"/v1/files/operations/{shared_op_id}",
                                          headers=HEADERS_A)).json()
    assert alice_still["payload"]["kind"] == "restore"


async def test_stale_revision_rejections_and_not_yours_equals_unknown(aiohttp_client: Any) -> None:
    app, store, *_ = await _setup_world()
    client = await aiohttp_client(app)

    doc_a, doc_b = uuid4(), uuid4()
    await store.create(
        document_id=doc_a, platform=ROOM_A[0], conversation_id=ROOM_A[1],
        created_by="alice", revision=_rev("Alice v1", sha=SHA_1),
    )
    await store.add_revision(
        document_id=doc_a, base_revision=1, revision=_rev("Alice v2", sha=SHA_2),
    )
    await store.create(
        document_id=doc_b, platform=ROOM_B[0], conversation_id=ROOM_B[1],
        created_by="bob", revision=_rev("Bob private", sha=SHA_1),
    )

    # Stale observed_revision rejected with current revision, nothing changed, record stored.
    stale_id = str(uuid4())
    r_stale = await client.post(
        "/v1/files/operations",
        json={"id": stale_id, "kind": "archive", "subject": str(doc_a), "observed_revision": 1},
        headers=HEADERS_A,
    )
    b_stale = await r_stale.json()
    assert r_stale.status == 200 and b_stale["outcome"] == "rejected"
    assert b_stale["payload"]["reason"] == "stale_revision"
    assert b_stale["payload"]["revision"] == 2
    assert (await store.get(document_id=doc_a)).summary.state == "active"
    saved = await (await client.get(f"/v1/files/operations/{stale_id}",
                                    headers=HEADERS_A)).json()
    assert saved["outcome"] == "ok" and saved["payload"] == b_stale["payload"]

    # Stale observed_revision on revision restore still reports stale_revision with head.
    r_stale_rev = await client.post(
        "/v1/files/operations",
        json={"id": str(uuid4()), "kind": "restore", "subject": str(doc_a),
              "observed_revision": 1, "revision": 1},
        headers=HEADERS_A,
    )
    b_stale_rev = await r_stale_rev.json()
    assert r_stale_rev.status == 200 and b_stale_rev["outcome"] == "rejected"
    assert b_stale_rev["payload"]["reason"] == "stale_revision"
    assert b_stale_rev["payload"]["revision"] == 2

    # Already-current and missing-revision rejections on restore.
    r_cur = await client.post(
        "/v1/files/operations",
        json={"id": str(uuid4()), "kind": "restore", "subject": str(doc_a),
              "observed_revision": 2, "revision": 2},
        headers=HEADERS_A,
    )
    assert (await r_cur.json())["payload"]["reason"] == "already_current"
    r_miss = await client.post(
        "/v1/files/operations",
        json={"id": str(uuid4()), "kind": "restore", "subject": str(doc_a),
              "observed_revision": 2, "revision": 9},
        headers=HEADERS_A,
    )
    assert (await r_miss.json())["payload"]["reason"] == "no_such_revision"

    # Archived document refuses revision restore with not_active.
    await store.set_state(document_id=doc_a, state="archived", set_by="alice")
    r_inact = await client.post(
        "/v1/files/operations",
        json={"id": str(uuid4()), "kind": "restore", "subject": str(doc_a),
              "observed_revision": 2, "revision": 1},
        headers=HEADERS_A,
    )
    assert (await r_inact.json())["payload"]["reason"] == "not_active"

    # Invalid stored spec refuses revision restore with invalid_document.
    await store.set_state(document_id=doc_a, state="active", set_by="alice")
    await store.add_revision(
        document_id=doc_a, base_revision=2,
        revision=_rev("broken", sha="3" * 64, spec={"version": 9, "root": {"type": "Page"}}),
    )
    await store.add_revision(
        document_id=doc_a, base_revision=3, revision=_rev("Alice v4", sha="4" * 64),
    )
    r_inv = await client.post(
        "/v1/files/operations",
        json={"id": str(uuid4()), "kind": "restore", "subject": str(doc_a),
              "observed_revision": 4, "revision": 3},
        headers=HEADERS_A,
    )
    assert (await r_inv.json())["payload"]["reason"] == "invalid_document"

    # "Not yours" (Bob's doc) and "unknown" answer identically apart from echoed id/subject, time,
    # and trace; Bob's document is untouched.
    for kind in ("archive", "delete", "restore"):
        r_foreign = await client.post(
            "/v1/files/operations",
            json={"id": str(uuid4()), "kind": kind, "subject": str(doc_b), "observed_revision": 1},
            headers=HEADERS_A,
        )
        r_unknown = await client.post(
            "/v1/files/operations",
            json={"id": str(uuid4()), "kind": kind, "subject": str(uuid4()),
                  "observed_revision": 1},
            headers=HEADERS_A,
        )
        assert r_foreign.status == r_unknown.status == 200
        bf, bu = await r_foreign.json(), await r_unknown.json()
        assert bf["outcome"] == "rejected" and bf["payload"]["reason"] == "no_such_document"
        assert _strip_volatile(bf) == _strip_volatile(bu)
    assert (await store.get(document_id=doc_b)).summary.state == "active"


class _RevokeOnSecondAskGrantStore(FakeGrantStore):
    """Revokes ROOM_A or fails on the second `ask()` call of a request."""

    def __init__(self, *, fail_second: bool = False) -> None:
        super().__init__(FakeStatementRecord())
        self.calls = 0
        self.first: tuple[Any, ...] = ()
        self.arm = False
        self.fail_second = fail_second

    async def ask(self, questions: Any, registry: Any) -> Any:
        questions = tuple(questions)
        if self.arm and self.calls == 0:
            self.first = questions
        if self.arm and questions == self.first:
            self.calls += 1
            if self.calls == 2:
                if self.fail_second:
                    self.down = True
                else:
                    taken_back(self, ADDR_A)
        return await super().ask(questions, registry)


@pytest.mark.parametrize("fail_second", [False, True])
async def test_losing_access_between_first_check_and_write_blocks_change(
    aiohttp_client: Any, fail_second: bool,
) -> None:
    grants = _RevokeOnSecondAskGrantStore(fail_second=fail_second)
    app, store, _bindings, _statements, _, _authority, _metrics = await _setup_world(
        grant_store=grants,
    )
    client = await aiohttp_client(app)

    # Bob created this doc in Room A so Alice can act ONLY while she has Room A access.
    doc_id = uuid4()
    await store.create(
        document_id=doc_id, platform=ROOM_A[0], conversation_id=ROOM_A[1],
        created_by="bob", revision=_rev("Shared v1", sha=SHA_1),
    )
    await store.add_revision(
        document_id=doc_id, base_revision=1, revision=_rev("Shared v2", sha=SHA_2),
    )

    # Positive control: Alice can archive and un-archive while access holds.
    pos_id = str(uuid4())
    pos = await client.post(
        "/v1/files/operations",
        json={"id": pos_id, "kind": "archive", "subject": str(doc_id), "observed_revision": 2},
        headers=HEADERS_A,
    )
    assert pos.status == 200 and (await pos.json())["outcome"] == "complete"
    await store.set_state(document_id=doc_id, state="active", set_by="bob")

    # Arm revocation/failure on the 2nd check for both archive and revision restore.
    held = grants.statements.statements
    for payload in (
        {"kind": "archive", "subject": str(doc_id), "observed_revision": 2},
        {"kind": "restore", "subject": str(doc_id), "observed_revision": 2, "revision": 1},
    ):
        grants.statements.statements = held
        grants.arm = False
        grants.down = False
        grants.calls = 0

        grants.arm = True
        op_id = str(uuid4())
        resp = await client.post(
            "/v1/files/operations", json={"id": op_id, **payload}, headers=HEADERS_A,
        )
        body = await resp.json()
        assert grants.calls == 2
        if fail_second:
            assert resp.status == 503 and body["outcome"] == "unavailable"
            assert await store.operation(actor="alice", operation_id=UUID(op_id)) is None
        else:
            assert resp.status == 200 and body["outcome"] == "rejected"
            assert body["payload"]["reason"] == "no_such_document"
        cur = await store.get(document_id=doc_id)
        assert cur is not None and cur.summary.state == "active" and cur.summary.revision == 2

    # Even while grants are down or revoked, Alice can still read back her own earlier record.
    grants.arm = False
    grants.down = True
    read_back = await client.get(f"/v1/files/operations/{pos_id}", headers=HEADERS_A)
    assert read_back.status == 200 and (await read_back.json())["outcome"] == "ok"


async def test_pre_transaction_failure_is_unavailable_and_lost_commit_is_uncertain(
    aiohttp_client: Any,
) -> None:
    app, store, *_ = await _setup_world()
    client = await aiohttp_client(app)
    doc_id = uuid4()
    await store.create(
        document_id=doc_id, platform=ROOM_A[0], conversation_id=ROOM_A[1],
        created_by="alice", revision=_rev("Doc"),
    )

    async def refused(**_kwargs: Any) -> Any:
        raise ConnectionRefusedError("refused before begin")

    store.change_state = refused  # type: ignore[method-assign]
    pre_id = str(uuid4())
    r_pre = await client.post(
        "/v1/files/operations",
        json={"id": pre_id, "kind": "archive", "subject": str(doc_id), "observed_revision": 1},
        headers=HEADERS_A,
    )
    b_pre = await r_pre.json()
    assert r_pre.status == 503 and b_pre["outcome"] == "unavailable" and b_pre["payload"] is None
    assert (await store.get(document_id=doc_id)).summary.state == "active"
    assert await store.operation(actor="alice", operation_id=UUID(pre_id)) is None

    async def lost_commit(**_kwargs: Any) -> Any:
        raise DocumentCommitUncertainError("commit answer lost")

    store.change_state = lost_commit  # type: ignore[method-assign]
    r_unc = await client.post(
        "/v1/files/operations",
        json={"id": str(uuid4()), "kind": "archive", "subject": str(doc_id),
              "observed_revision": 1},
        headers=HEADERS_A,
    )
    b_unc = await r_unc.json()
    assert r_unc.status == 503 and b_unc["outcome"] == "uncertain" and b_unc["payload"] is None


async def test_cookie_requires_matching_origin_while_bearer_and_read_need_none(
    aiohttp_client: Any,
) -> None:
    app, store, *_ = await _setup_world(portal_origin=PORTAL_ORIGIN)
    client = await aiohttp_client(app)

    doc_id = uuid4()
    await store.create(
        document_id=doc_id, platform=ROOM_A[0], conversation_id=ROOM_A[1],
        created_by="alice", revision=_rev("Cookie doc"),
    )
    cookie_header = {"Cookie": f"{SESSION_COOKIE_NAME}={TOKEN_A}"}

    # Cookie with no Origin -> 403, nothing changed, no record.
    op_no_origin = str(uuid4())
    r_none = await client.post(
        "/v1/files/operations",
        json={"id": op_no_origin, "kind": "archive", "subject": str(doc_id),
              "observed_revision": 1},
        headers=cookie_header,
    )
    assert r_none.status == 403
    assert (await store.get(document_id=doc_id)).summary.state == "active"
    assert await store.operation(actor="alice", operation_id=UUID(op_no_origin)) is None

    # Cookie with foreign Origin -> 403, nothing changed.
    r_foreign = await client.post(
        "/v1/files/operations",
        json={"id": str(uuid4()), "kind": "archive", "subject": str(doc_id),
              "observed_revision": 1},
        headers={**cookie_header, "Origin": "https://evil.example"},
    )
    assert r_foreign.status == 403
    assert (await store.get(document_id=doc_id)).summary.state == "active"

    # Cookie with exact portal Origin -> 200 complete.
    op_ok = str(uuid4())
    r_ok = await client.post(
        "/v1/files/operations",
        json={"id": op_ok, "kind": "archive", "subject": str(doc_id), "observed_revision": 1},
        headers={**cookie_header, "Origin": PORTAL_ORIGIN},
    )
    assert r_ok.status == 200 and (await r_ok.json())["outcome"] == "complete"

    # Reading the record back with cookie and NO Origin -> 200 ok (it is a read).
    r_read = await client.get(f"/v1/files/operations/{op_ok}", headers=cookie_header)
    assert r_read.status == 200 and (await r_read.json())["outcome"] == "ok"

    # Bearer with NO Origin -> 200 complete.
    r_bearer = await client.post(
        "/v1/files/operations",
        json={"id": str(uuid4()), "kind": "restore", "subject": str(doc_id),
              "observed_revision": 1},
        headers=HEADERS_A,
    )
    assert r_bearer.status == 200 and (await r_bearer.json())["outcome"] == "complete"


async def test_publish_and_revise_answer_unsupported_and_store_nothing(
    aiohttp_client: Any,
) -> None:
    app, store, *_ = await _setup_world()
    client = await aiohttp_client(app)

    for payload in (
        {"id": str(uuid4()), "kind": "publish", "subject": str(uuid4()), "observed_revision": 1},
        {"id": str(uuid4()), "kind": "revise", "subject": str(uuid4()), "observed_revision": 1},
    ):
        resp = await client.post("/v1/files/operations", json=payload, headers=HEADERS_A)
        body = await resp.json()
        assert resp.status == 200
        assert body["outcome"] == "unsupported"
        assert body["payload"] is None
        read_back = await client.get(
            f"/v1/files/operations/{payload['id']}", headers=HEADERS_A,
        )
        assert (await read_back.json())["outcome"] == "nothing_found"
    assert store._operations == {}

    # publish without observed_revision is malformed (400).
    missing_rev = await client.post(
        "/v1/files/operations",
        json={"id": str(uuid4()), "kind": "publish", "subject": str(uuid4())},
        headers=HEADERS_A,
    )
    assert missing_rev.status == 400

    # Reusing an already-recorded operation id for publish or revise is operation_conflict.
    doc_id = uuid4()
    await store.create(
        document_id=doc_id, platform=ROOM_A[0], conversation_id=ROOM_A[1],
        created_by="alice", revision=_rev("Doc"),
    )
    recorded_id = str(uuid4())
    archived = await client.post(
        "/v1/files/operations",
        json={"id": recorded_id, "kind": "archive", "subject": str(doc_id), "observed_revision": 1},
        headers=HEADERS_A,
    )
    assert archived.status == 200 and (await archived.json())["outcome"] == "complete"
    for kind in ("publish", "revise"):
        reuse = await client.post(
            "/v1/files/operations",
            json={"id": recorded_id, "kind": kind, "subject": str(doc_id), "observed_revision": 1},
            headers=HEADERS_A,
        )
        body = await reuse.json()
        assert reuse.status == 200 and body["outcome"] == "rejected"
        assert body["payload"]["reason"] == "operation_conflict"
    kept = await (await client.get(
        f"/v1/files/operations/{recorded_id}", headers=HEADERS_A,
    )).json()
    assert kept["outcome"] == "ok" and kept["payload"]["kind"] == "archive"


CHAT = ("portal", "alice")
MAP = {"version": 1, "root": {"type": "Page", "props": {"title": "Trip"}, "children": [
    {"type": "Map", "props": {"places": [{"name": "Pier", "lat": LAT, "lng": LNG}],
                              "route": [[LAT, LNG]]}},
    {"type": "Markdown", "props": {"text": f"Meet at {WHERE}"}}]}}


async def _asked_outside(
    aiohttp_client: Any, *kinds: str,
) -> tuple[Outside, Any, dict[str, UUID]]:
    """An MCP client of Alice's, with a document of each kind of place."""
    _, store, bindings, _, _, authority, _ = await _setup_world()
    topology = FakeTopologySource(
        rooms={SCOPE_A.id: (UNIT.id, False), SCOPE_B.id: (UNIT.id, False)}, units={UNIT.id})
    readers = managed_readers((ROOM_A, ROOM_B), bindings=bindings, topology=topology,
                              authority=authority, unit=UNIT.id)
    common: Any = {"documents": store, "document_readers": readers, "topology": topology,
                   "authority": authority}
    made = {}
    for name, (room, of) in {"shared": (ROOM_A, "alice"), "other": (ROOM_B, "bob"),
                             "chat": (CHAT, "alice")}.items():
        made[name] = uuid4()
        await store.create(document_id=made[name], platform=room[0], conversation_id=room[1],
                           created_by=of, revision=_rev(f"Title {name}", spec=MAP))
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
