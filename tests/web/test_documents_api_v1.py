"""Web tests for the `files` contract on Nora's public v1 API door."""

from __future__ import annotations

import base64
import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from opentelemetry import trace
from opentelemetry.instrumentation import aiohttp_server
from opentelemetry.instrumentation._semconv import _StabilityMode
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from nora.app.api import build_public_door, public_routes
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
from nora.domain.api import encode_cursor
from nora.domain.authentication import PersonSession
from nora.domain.documents import DOCUMENT_QUERY_MAX, RevisionIn, handle_of
from nora.domain.identity import Identifier, room_handle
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
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore, FakeTopologySource
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord
from tests.web.document_readers import managed_readers

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
EXPIRES = NOW + timedelta(hours=24)
SHA_1 = "1" * 64
SHA_2 = "2" * 64
SHA_MEDIA = "9" * 64

UNIT = Scope(ScopeKind.UNIT, "family")
ROOM_A = ("signal", "room-a")
ROOM_B = ("signal", "room-b")
ROOM_OPEN = ("signal", "room-open")
SCOPE_A = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_A))
SCOPE_B = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_B))
SCOPE_OPEN = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_OPEN))
ADDR_A = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/room-a")
ADDR_B = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/room-b")
ADDR_OPEN = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/room-open")

TOKEN_A = "synthetic-doc-token-a-001"  # noqa: S105 — synthetic test fixture
TOKEN_B = "synthetic-doc-token-b-001"  # noqa: S105 — synthetic test fixture
HEADERS_A = {"Authorization": f"Bearer {TOKEN_A}"}
HEADERS_B = {"Authorization": f"Bearer {TOKEN_B}"}


def _rev(
    title: str,
    *,
    sha: str = SHA_1,
    text: str | None = None,
    media: tuple[str, ...] = (),
    written_by: str = "tag:1",
) -> RevisionIn:
    return RevisionIn(
        title=title,
        spec={"version": 1, "root": {"type": "Page", "props": {"title": title}, "children": []}},
        text=title if text is None else text,
        sha256=sha,
        media=media,
        written_by=written_by,
    )


def _place(at: str, *, walk_start: str | None = None, version: object = 1) -> str:
    return encode_cursor({"v": version, "s": walk_start or at, "t": at, "id": str(UUID(int=1))})


def _strip_volatile(body: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in body.items() if k not in {"when", "trace"}}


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


async def _publish(
    statements: FakeStatementRecord,
    authority: AuthorityService,
    *add: Statement,
) -> None:
    out = await statements.change(add=add, operation_id=f"op-{uuid4().hex[:8]}")
    assert out.status is OutcomeStatus.COMPLETE
    pub = await authority.publish()
    assert pub.status is OutcomeStatus.COMPLETE


async def _setup_world(
    *,
    grant_store: FakeGrantStore | None = None,
    metrics: Metrics | None = None,
) -> tuple[Any, ...]:
    bindings = FakeBindingStore()
    sessions = FakeSessionAuthority()
    statements = FakeStatementRecord()
    grants = grant_store if grant_store is not None else FakeGrantStore()
    topology = FakeTopologySource(
        rooms={
            SCOPE_A.id: (UNIT.id, False),
            SCOPE_B.id: (UNIT.id, False),
            SCOPE_OPEN.id: (UNIT.id, False),
        },
        units={UNIT.id},
    )
    authority = AuthorityService(bindings, statements, grants, topology)
    store = FakeDocumentStore()
    labels = {ROOM_A: "Kitchen", ROOM_B: "Workshop", ROOM_OPEN: "Lobby"}
    await _register(bindings, sessions, person_id="alice", display_name="Alice", token=TOKEN_A)
    await _register(bindings, sessions, person_id="bob", display_name="Bob", token=TOKEN_B)
    await bindings.set_membership(person_id="alice", scope=SCOPE_A, member=True, source="authored")
    await bindings.set_membership(person_id="bob", scope=SCOPE_B, member=True, source="authored")
    await _publish(
        statements,
        authority,
        Statement(Identity("alice"), Action.VIEW, ADDR_A, Effect.ALLOW, authored()),
        Statement(Identity("bob"), Action.VIEW, ADDR_B, Effect.ALLOW, authored()),
        Statement(ANYONE, Action.VIEW, ADDR_OPEN, Effect.ALLOW, authored()),
    )
    readers = managed_readers(
        (ROOM_A, ROOM_B, ROOM_OPEN), bindings=bindings, topology=topology,
        authority=authority, unit=UNIT.id)
    door_metrics = metrics if metrics is not None else Metrics()
    app = build_public_door(
        routes=public_routes(
            bindings=bindings,
            sessions=sessions,
            documents=store,
            document_readers=readers,
            topology=topology,
            authority=authority,
            room_label=lambda p, c: labels.get((p, c), ""),
        ),
        metrics=door_metrics,
        bindings=bindings,
        sessions=sessions,
    )
    return app, store, bindings, statements, grants, authority, door_metrics


async def test_contract_document_matches_router_and_rejects_malformed_inputs(
    aiohttp_client: Any,
) -> None:
    app, *_ = await _setup_world()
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
    for expected in (
        ("get", "/v1/files/documents"),
        ("get", "/v1/files/documents/{id}"),
        ("get", "/v1/files/documents/{id}/revisions"),
        ("get", "/v1/files/documents/{id}/revisions/{n}"),
        ("post", "/v1/files/queries"),
    ):
        assert expected in doc_pairs

    # Query params & cursor validation on GET list: unknown, bad state, bad limit, bad cursor -> 400
    for bad_qs in (
        "?unknown=1",
        "?state=deleted",
        "?state=active&state=archived",
        "?limit=0",
        "?limit=51",
        "?limit=abc",
        "?limit=01",
        "?cursor=not-valid-base64!!!",
        "?cursor=",
        f"?cursor={encode_cursor({'wrong': 1})}",
        f"?cursor={_place('0001-01-01T00:00:00+14:00')}",
        f"?cursor={_place('9999-12-31T23:59:59-14:00')}",
        f"?cursor={_place('2026-12-20T00:00:00')}",
        f"?cursor={_place('2026-12-21T00:00:00Z', walk_start='2026-12-20T00:00:00Z')}",
        f"?cursor={_place('2026-12-20T00:00:00Z', version=True)}",
    ):
        bad = await client.get(f"/v1/files/documents{bad_qs}", headers=HEADERS_A)
        assert bad.status == 400, bad_qs
        assert await bad.json() == {"error": "bad_request"}

    # Unknown query params on item and sub-collection routes -> 400.
    bad_item_qs = await client.get(
        f"/v1/files/documents/{uuid4()}?extra=1", headers=HEADERS_A,
    )
    assert bad_item_qs.status == 400

    # POST /v1/files/queries: bad JSON, unknown collection, blank query, oversize query,
    # extra field, bad limit -> 400; body > 4096 -> 413.
    bad_json = await client.post(
        "/v1/files/queries", data=b"{broken", headers=HEADERS_A,
    )
    assert bad_json.status == 400
    for payload in (
        {"collection": "unknown", "words": "hi"},
        {"words": "hi"},
        {"collection": "documents", "words": "   "},
        {"collection": "documents", "words": "a\x00b"},
        {"collection": "documents", "words": "a\ud800b"},
        {"collection": "documents", "words": "x" * (DOCUMENT_QUERY_MAX + 1)},
        {"collection": "documents", "words": "hi", "state": "deleted"},
        {"collection": "documents", "words": "hi", "extra": True},
        {"collection": "documents", "words": "hi", "limit": 51},
        {"collection": "documents", "words": "hi", "limit": True},
        {"collection": "documents", "words": "hi", "limit": None},
        {"collection": "documents", "words": "hi", "cursor": "%%%"},
    ):
        r = await client.post("/v1/files/queries", json=payload, headers=HEADERS_A)
        assert r.status == 400, payload

    too_big = await client.post(
        "/v1/files/queries",
        data=b"{" + b" " * 5000 + b"}",
        headers=HEADERS_A,
    )
    assert too_big.status == 413


async def test_room_visibility_creator_visibility_and_not_found_parity(
    aiohttp_client: Any,
) -> None:
    app, store, bindings, statements, _grants, authority, _metrics = await _setup_world()
    client = await aiohttp_client(app)

    # A third person NOT in Room A authors a doc in Room A.
    await bindings.register(
        person=ManagedPerson(
            person_id="carol", lifecycle=PersonLifecycle.ACTIVE, display_name="Carol",
        ),
        account=ManagedAccount(
            account_id="acct-carol",
            person_id="carol",
            platform="signal",
            identifiers=frozenset({Identifier("signal", "uuid", "sig-carol")}),
            state=AccountState.BOUND,
        ),
    )

    doc_own, doc_outsider, doc_b = uuid4(), uuid4(), uuid4()
    await store.create(
        document_id=doc_own, platform=ROOM_A[0], conversation_id=ROOM_A[1],
        created_by="alice",
        revision=_rev("Alice v1", sha=SHA_1, media=(SHA_MEDIA,), written_by="tag:42"),
    )
    await store.create(
        document_id=doc_outsider, platform=ROOM_A[0], conversation_id=ROOM_A[1],
        created_by="carol", revision=_rev("Carol doc in Room A"),
    )
    await store.create(
        document_id=doc_b, platform=ROOM_B[0], conversation_id=ROOM_B[1],
        created_by="bob", revision=_rev("Bob private"),
    )

    # Alice lists documents: sees Room A docs, never Room B, never conversation_id.
    listed = await client.get("/v1/files/documents", headers=HEADERS_A)
    assert listed.status == 200
    body = await listed.json()
    assert body["outcome"] == "ok"
    assert "room-a" not in json.dumps(body)
    by_id = {item["id"]: item for item in body["payload"]["items"]}
    assert set(by_id) == {str(doc_own), str(doc_outsider)}
    assert by_id[str(doc_own)]["room"] == {
        "id": room_handle(":".join(ROOM_A)), "name": "Kitchen"}
    assert by_id[str(doc_own)]["platform"] == "signal"
    assert by_id[str(doc_own)]["created_by"] == {"id": "alice", "name": "Alice"}
    assert "spec" not in by_id[str(doc_own)]
    assert "conversation_id" not in by_id[str(doc_own)]
    # Carol is not in any room Alice can view -> created_by is left out.
    assert by_id[str(doc_outsider)]["created_by"] is None

    # Open by UUID and by 12-char handle: both return detail with spec and media.
    for ref in (str(doc_own), handle_of(doc_own)):
        opened = await client.get(f"/v1/files/documents/{ref}", headers=HEADERS_A)
        assert opened.status == 200
        detail = (await opened.json())["payload"]
        assert detail["id"] == str(doc_own)
        assert detail["spec"]["root"]["props"]["title"] == "Alice v1"
        assert detail["media"] == [SHA_MEDIA]

    # Losing Room A closes what Alice asked for there too.
    await _publish(
        statements,
        authority,
        Statement(Identity("alice"), Action.VIEW, ADDR_A, Effect.DENY, authored()),
    )
    own_after_leave = await client.get(f"/v1/files/documents/{doc_own}", headers=HEADERS_A)
    assert own_after_leave.status == 200
    assert (await own_after_leave.json())["outcome"] == "nothing_found"

    # Bob's document and unknown UUID produce byte-equal answers (ignoring when and trace).
    unknown_id = uuid4()
    for not_yours, unknown in (
        (f"/v1/files/documents/{doc_b}", f"/v1/files/documents/{unknown_id}"),
        (
            f"/v1/files/documents/{handle_of(doc_b)}",
            f"/v1/files/documents/{handle_of(unknown_id)}",
        ),
        (
            f"/v1/files/documents/{doc_b}/revisions",
            f"/v1/files/documents/{unknown_id}/revisions",
        ),
        (
            f"/v1/files/documents/{doc_b}/revisions/1",
            f"/v1/files/documents/{unknown_id}/revisions/1",
        ),
    ):
        r1 = await client.get(not_yours, headers=HEADERS_A)
        r2 = await client.get(unknown, headers=HEADERS_A)
        assert r1.status == r2.status == 200
        b1, b2 = await r1.json(), await r2.json()
        assert b1["outcome"] == "nothing_found"
        assert b1["payload"] is None
        assert json.dumps(_strip_volatile(b1), sort_keys=True) == json.dumps(
            _strip_volatile(b2), sort_keys=True,
        )


async def test_revisions_list_and_single_revision_show_writer_and_spec(
    aiohttp_client: Any,
) -> None:
    app, store, *_ = await _setup_world()
    client = await aiohttp_client(app)

    doc_own = uuid4()
    await store.create(
        document_id=doc_own, platform=ROOM_A[0], conversation_id=ROOM_A[1],
        created_by="alice",
        revision=_rev("Alice v1", sha=SHA_1, media=(SHA_MEDIA,), written_by="tag:42"),
    )
    await store.add_revision(
        document_id=doc_own,
        base_revision=1,
        revision=_rev("Alice v2", sha=SHA_2, media=(SHA_MEDIA,), written_by="portal:alice"),
    )

    revs_resp = await client.get(f"/v1/files/documents/{doc_own}/revisions", headers=HEADERS_A)
    assert revs_resp.status == 200
    revs = (await revs_resp.json())["payload"]["items"]
    assert [(r["revision"], r["title"], r["author"]) for r in revs] == [
        (2, "Alice v2", "person"),
        (1, "Alice v1", "nora"),
    ]
    # The history is paged like any list: one revision a page, newest first.
    base = f"/v1/files/documents/{doc_own}/revisions"
    page1 = (await (await client.get(f"{base}?limit=1", headers=HEADERS_A)).json())["payload"]
    assert [r["revision"] for r in page1["items"]] == [2] and page1["complete"] is True
    page2 = (await (await client.get(
        f"{base}?limit=1&cursor={page1['next_cursor']}", headers=HEADERS_A)).json())["payload"]
    assert [r["revision"] for r in page2["items"]] == [1] and page2["complete"] is True
    assert page2["next_cursor"] is None
    for bad in ("?limit=0", f"?cursor={_place('2026-12-20T00:00:00Z')}",
                f"?cursor={encode_cursor({'v': True, 'r': 2})}"):
        assert (await client.get(f"{base}{bad}", headers=HEADERS_A)).status == 400
    rev1_resp = await client.get(
        f"/v1/files/documents/{doc_own}/revisions/1", headers=HEADERS_A,
    )
    assert rev1_resp.status == 200
    rev1 = (await rev1_resp.json())["payload"]
    assert rev1["revision"] == 1
    assert rev1["author"] == "nora"
    assert rev1["spec"]["root"]["props"]["title"] == "Alice v1"
    assert rev1["media"] == [SHA_MEDIA]

    # Deleted document's revisions return nothing_found.
    assert await store.set_state(document_id=doc_own, state="deleted", set_by="alice")
    gone_list = await client.get(f"/v1/files/documents/{doc_own}/revisions", headers=HEADERS_A)
    gone_one = await client.get(f"/v1/files/documents/{doc_own}/revisions/1", headers=HEADERS_A)
    assert (await gone_list.json())["outcome"] == "nothing_found"
    assert (await gone_one.json())["outcome"] == "nothing_found"


class _RevokeOnSecondAskGrantStore(FakeGrantStore):
    """Revokes ROOM_A when a request asks its first question again (between check and release)."""

    def __init__(self, *, fail_second: bool = False) -> None:
        super().__init__()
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
                    self._statements = frozenset(
                        st for st in self._statements if st.resource != ADDR_A
                    )
        return await super().ask(questions, registry)


@pytest.mark.parametrize("fail_second", [False, True])
async def test_losing_access_between_first_question_and_release_never_leaks(
    aiohttp_client: Any, fail_second: bool,
) -> None:
    grants = _RevokeOnSecondAskGrantStore(fail_second=fail_second)
    app, store, _bindings, _statements, _, authority, _metrics = await _setup_world(
        grant_store=grants,
    )
    client = await aiohttp_client(app)

    # Bob created this doc in Room A, so Alice reads it ONLY via Room A access.
    doc_id = uuid4()
    await store.create(
        document_id=doc_id,
        platform=ROOM_A[0],
        conversation_id=ROOM_A[1],
        created_by="bob",
        revision=_rev("Shared secret"),
    )

    routes_to_check: tuple[tuple[str, str, dict[str, Any] | None], ...] = (
        ("GET", "/v1/files/documents", None),
        ("POST", "/v1/files/queries", {"collection": "documents", "words": "Shared"}),
        ("GET", f"/v1/files/documents/{doc_id}", None),
        ("GET", f"/v1/files/documents/{handle_of(doc_id)}", None),
        ("GET", f"/v1/files/documents/{doc_id}/revisions", None),
        ("GET", f"/v1/files/documents/{doc_id}/revisions/1", None),
    )

    for method, path, payload in routes_to_check:
        # Restore Alice's Room A access cleanly before each route probe.
        grants.arm = False
        grants.down = False
        grants.calls = 0
        await authority.publish()

        # Positive control: Alice sees it while access holds.
        pos = await client.request(method, path, json=payload, headers=HEADERS_A)
        assert pos.status == 200
        pos_body = await pos.json()
        assert pos_body["outcome"] == "ok"

        # Now arm revocation between check 1 and check 2.
        grants.calls = 0
        grants.arm = True
        resp = await client.request(method, path, json=payload, headers=HEADERS_A)
        body = await resp.json()
        assert grants.calls == 2, f"expected two access checks for {method} {path}"
        if fail_second:
            assert resp.status == 503
            assert body["outcome"] == "unavailable"
            assert body["payload"] is None
        elif method == "POST" or path == "/v1/files/documents":
            assert resp.status == 200
            assert body["outcome"] == "ok"
            assert body["payload"]["items"] == []
        else:
            assert resp.status == 200
            assert body["outcome"] == "nothing_found"
            assert body["payload"] is None


async def test_a_page_whose_last_row_is_lost_gives_no_cursor_naming_it(aiohttp_client: Any) -> None:
    grants = _RevokeOnSecondAskGrantStore()
    app, store, *_ = await _setup_world(grant_store=grants)
    client = await aiohttp_client(app)
    bobs = uuid4()
    for doc_id, by in ((uuid4(), "alice"), (bobs, "bob"), (uuid4(), "alice")):
        await store.create(document_id=doc_id, platform=ROOM_A[0], conversation_id=ROOM_A[1],
                           created_by=by, revision=_rev(f"by {by}"))
    grants.arm = True  # Alice loses Room A between the first check and release
    resp = await client.get("/v1/files/documents?limit=2", headers=HEADERS_A)
    body = await resp.json()
    assert resp.status == 503 and body["outcome"] == "unavailable"
    assert str(bobs) not in json.dumps(body)


@pytest.mark.parametrize("method,path,payload", [
    ("GET", "/v1/files/documents", None),
    ("POST", "/v1/files/queries", {"collection": "documents", "words": "Shared"}),
    ("GET", "/v1/files/documents/{doc}", None),
])
async def test_losing_access_while_creators_are_looked_up_never_leaks(
    aiohttp_client: Any, monkeypatch: pytest.MonkeyPatch,
    method: str, path: str, payload: dict[str, Any] | None,
) -> None:
    app, store, bindings, _statements, grants, _authority, _metrics = await _setup_world()
    client = await aiohttp_client(app)
    doc_id = uuid4()
    await store.create(
        document_id=doc_id, platform=ROOM_A[0], conversation_id=ROOM_A[1],
        created_by="bob", revision=_rev("Shared secret"),
    )
    url = path.format(doc=doc_id)
    assert (await (await client.request(method, url, json=payload, headers=HEADERS_A)).json())[
        "outcome"] == "ok"
    real = bindings.memberships_for

    async def revoke_then_read(person_id: str) -> Any:
        grants._statements = frozenset(st for st in grants._statements if st.resource != ADDR_A)
        return await real(person_id)

    monkeypatch.setattr(bindings, "memberships_for", revoke_then_read)
    body = await (await client.request(method, url, json=payload, headers=HEADERS_A)).json()
    assert "Shared secret" not in json.dumps(body)
    if path.endswith("{doc}"):
        assert body["outcome"] == "nothing_found"
    else:
        assert body["outcome"] == "ok" and body["payload"]["items"] == []


async def test_anyone_viewable_room_gives_nobody_its_documents_except_creator(
    aiohttp_client: Any,
) -> None:
    app, store, bindings, *_ = await _setup_world()
    # Even if Bob is explicitly recorded as a member of ROOM_OPEN, an open room names nobody.
    await bindings.set_membership(person_id="bob", scope=SCOPE_OPEN, member=True, source="authored")
    client = await aiohttp_client(app)

    open_doc = uuid4()
    await store.create(
        document_id=open_doc,
        platform=ROOM_OPEN[0],
        conversation_id=ROOM_OPEN[1],
        created_by="alice",
        revision=_rev("Open room note"),
    )

    # Bob sees nothing from the open room by list, query, id, handle or revisions.
    bob_list = await client.get("/v1/files/documents", headers=HEADERS_B)
    assert (await bob_list.json())["payload"]["items"] == []
    bob_query = await client.post(
        "/v1/files/queries",
        json={"collection": "documents", "words": "Open room"},
        headers=HEADERS_B,
    )
    assert (await bob_query.json())["payload"]["items"] == []
    for path in (
        f"/v1/files/documents/{open_doc}",
        f"/v1/files/documents/{handle_of(open_doc)}",
        f"/v1/files/documents/{open_doc}/revisions",
        f"/v1/files/documents/{open_doc}/revisions/1",
    ):
        r = await client.get(path, headers=HEADERS_B)
        assert (await r.json())["outcome"] == "nothing_found", path

    # Alice (who asked for it) still reads her own document; room name is withheld.
    alice_open = await client.get(f"/v1/files/documents/{open_doc}", headers=HEADERS_A)
    assert alice_open.status == 200
    alice_body = await alice_open.json()
    assert alice_body["outcome"] == "ok"
    assert alice_body["payload"]["id"] == str(open_doc)
    assert alice_body["payload"]["room"] is None


async def test_walking_pages_handles_ties_revision_hiding_and_foreign_cursor(
    aiohttp_client: Any,
) -> None:
    app, store, *_ = await _setup_world()
    client = await aiohttp_client(app)

    ids = [
        UUID("00000000-0000-4000-8000-000000000001"),
        UUID("00000000-0000-4000-8000-000000000010"),
        UUID("00000000-0000-4000-8000-000000000020"),
        UUID("00000000-0000-4000-8000-000000000030"),
        UUID("00000000-0000-4000-8000-000000000040"),
    ]
    for idx, doc_id in enumerate(ids):
        await store.create(
            document_id=doc_id,
            platform=ROOM_A[0],
            conversation_id=ROOM_A[1],
            created_by="alice",
            revision=_rev(f"Doc-{idx}"),
        )
    # Tie ids[1] and ids[2] on exact creation time (earlier than FakeDocumentStore._now()).
    tied = datetime(2026, 9, 1, 10, 0, 5, 111222, tzinfo=UTC)
    times = [
        datetime(2026, 9, 1, 10, 0, 9, 0, tzinfo=UTC),
        tied,
        tied,
        datetime(2026, 9, 1, 10, 0, 3, 0, tzinfo=UTC),
        datetime(2026, 9, 1, 10, 0, 1, 0, tzinfo=UTC),
    ]
    for doc_id, at in zip(ids, times, strict=True):
        rev_in, _ = store._revisions[doc_id][0]
        store._revisions[doc_id][0] = (rev_in, at)
        store._rooms[doc_id] = (*store._rooms[doc_id][:3], at)

    p1 = await (await client.get("/v1/files/documents?limit=2", headers=HEADERS_A)).json()
    assert [i["id"] for i in p1["payload"]["items"]] == [str(ids[0]), str(ids[1])]
    cursor_1 = p1["payload"]["next_cursor"]
    assert cursor_1 is not None
    assert p1["payload"]["complete"] is True

    # Cursor carries no person name, room name or title.
    padded = cursor_1 + "=" * ((4 - len(cursor_1) % 4) % 4)
    raw_cursor = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
    for secret_name in ("alice", "Alice", "Kitchen", "Doc-"):
        assert secret_name not in raw_cursor

    # Bob using Alice's cursor sees nothing of Alice's documents.
    bob_with_cursor = await (
        await client.get(f"/v1/files/documents?cursor={cursor_1}", headers=HEADERS_B)
    ).json()
    assert bob_with_cursor["payload"]["items"] == []

    # Mid-walk: revise ids[0] (walked) and ids[2] (not yet: a revision never moves it out of
    # the walk), and archive ids[3] (not yet walked).
    for revised in (ids[0], ids[2]):
        await store.add_revision(
            document_id=revised, base_revision=1, revision=_rev("revised", sha=SHA_2),
        )
    await store.set_state(document_id=ids[3], state="archived", set_by="alice")

    p2 = await (
        await client.get(f"/v1/files/documents?limit=2&cursor={cursor_1}", headers=HEADERS_A)
    ).json()
    assert [i["id"] for i in p2["payload"]["items"]] == [str(ids[2]), str(ids[4])]
    assert p2["payload"]["next_cursor"] is None
    assert p2["payload"]["complete"] is True


async def test_query_metacharacters_and_planted_phrase_absent_from_logs_metrics_and_traces(
    aiohttp_client: Any,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "_TRACER_PROVIDER", provider)

    metrics = Metrics()
    try:
        app, store, *_ = await _setup_world(metrics=metrics)
        client = await aiohttp_client(app)

        planted = "orchid_ember_9417"
        doc_match = uuid4()
        doc_decoy = uuid4()
        await store.create(
            document_id=doc_match,
            platform=ROOM_A[0],
            conversation_id=ROOM_A[1],
            created_by="alice",
            revision=_rev("Literal target", text=f"100% {planted} ok"),
        )
        await store.create(
            document_id=doc_decoy,
            platform=ROOM_A[0],
            conversation_id=ROOM_A[1],
            created_by="alice",
            revision=_rev("Wildcard decoy", text="100X orchidXemberX9417 ok"),
        )

        with caplog.at_level(logging.DEBUG):
            ok_resp = await client.post(
                "/v1/files/queries",
                json={"collection": "documents", "words": f"% {planted}"},
                headers=HEADERS_A,
            )
            # Also trigger a 400 carrying the planted phrase to confirm errors never log it.
            bad_resp = await client.post(
                "/v1/files/queries",
                json={"collection": "documents", "words": f"% {planted}", "bogus": 1},
                headers=HEADERS_A,
            )

        assert ok_resp.status == 200
        ok_body = await ok_resp.json()
        assert [item["id"] for item in ok_body["payload"]["items"]] == [str(doc_match)]
        assert bad_resp.status == 400

        assert planted not in caplog.text
        assert planted not in metrics.render()
        spans = exporter.get_finished_spans()
        assert spans, "positive control: tracing recorded spans"
        for sp in spans:
            assert planted not in sp.name
            for k, v in (sp.attributes or {}).items():
                assert planted not in str(k)
                assert planted not in str(v)
            for ev in sp.events:
                assert planted not in ev.name
                for k, v in (ev.attributes or {}).items():
                    assert planted not in str(k)
                    assert planted not in str(v)
    finally:
        provider.shutdown()


@pytest.mark.parametrize("semconv", [_StabilityMode.DEFAULT, _StabilityMode.HTTP_DUP])
async def test_server_spans_name_the_route_template_never_the_path_or_query(
    aiohttp_client: Any, monkeypatch: pytest.MonkeyPatch, semconv: _StabilityMode,
) -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "_TRACER_PROVIDER", provider)
    try:
        app, *_ = await _setup_world()
        # Set after the app is built, which initialises the instrumentation's own mode.
        monkeypatch.setattr(aiohttp_server, "_sem_conv_opt_in_mode", semconv)
        client = await aiohttp_client(app)
        for path in ("/v1/files/documents/planted-id", "/v1/nowhere/planted-id"):
            await client.get(f"{path}?unit=planted-query", headers=HEADERS_A)

        item, unmatched = exporter.get_finished_spans()
        for span, route in ((item, "/v1/files/documents/{id}"), (unmatched, "/{unmatched}")):
            assert "planted" not in span.to_json()
            assert span.attributes["http.target"] == route
            assert span.attributes["http.url"].endswith(route)
            if semconv is _StabilityMode.HTTP_DUP:
                assert span.attributes["url.path"] == route
        assert item.name == "GET /v1/files/documents/{id}"
        assert unmatched.name == "GET"
    finally:
        provider.shutdown()
