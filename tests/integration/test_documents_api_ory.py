"""Integration tests: real Postgres `SqlDocumentStore` and pinned Ory Keto v26.2.0
serving `documents` reads on Nora's public v1 API door."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import aiohttp
import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from nora.app.api import build_public_door, public_routes
from nora.app.blobs_api import public_blobs
from nora.documents import encode_blob_key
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
from nora.domain.documents import RevisionIn, handle_of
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
from nora.testing import FakeBlobStore
from nora.testing.managed import FakeTopologySource
from nora.testing.session_authority import FakeSessionAuthority
from tests.integration.managed_ory import _docker, ory_stack
from tests.web.document_readers import managed_readers

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
EXPIRES = NOW + timedelta(hours=24)
SHA_1 = "a" * 64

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

TOKEN_A = "synthetic-keto-doc-token-a"  # noqa: S105 — synthetic test fixture
TOKEN_B = "synthetic-keto-doc-token-b"  # noqa: S105 — synthetic test fixture
HEADERS_A = {"Authorization": f"Bearer {TOKEN_A}"}
HEADERS_B = {"Authorization": f"Bearer {TOKEN_B}"}


def _rev(
    title: str,
    *,
    sha: str = SHA_1,
    text: str | None = None,
    media: tuple[str, ...] = (),
) -> RevisionIn:
    return RevisionIn(
        title=title,
        spec={"version": 1, "root": {"type": "Page", "props": {"title": title}, "children": []}},
        text=title if text is None else text,
        sha256=sha,
        media=media,
        written_by="tag:1",
    )


def _strip_volatile(body: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in body.items() if k not in {"when", "trace"}}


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


async def _assert_isolation_and_open_room(
    http: aiohttp.ClientSession,
    base: str,
    *,
    doc_a: UUID,
    doc_a_decoy: UUID,
    doc_b: UUID,
    doc_open: UUID,
    planted: str,
) -> None:
    async with http.get(f"{base}/v1/files/documents", headers=HEADERS_A) as r:
        assert r.status == 200
        a_ids = {item["id"] for item in (await r.json())["payload"]["items"]}
        assert a_ids == {str(doc_a), str(doc_a_decoy), str(doc_open)}
        assert str(doc_b) not in a_ids

    async with http.get(f"{base}/v1/files/documents", headers=HEADERS_B) as r:
        assert r.status == 200
        b_ids = {item["id"] for item in (await r.json())["payload"]["items"]}
        assert b_ids == {str(doc_b)}
        assert str(doc_a) not in b_ids
        assert str(doc_open) not in b_ids

    # Query isolation: Bob searching Alice's phrase sees only his own matching doc.
    async with http.post(
        f"{base}/v1/files/queries",
        json={"collection": "documents", "words": f"% {planted}"},
        headers=HEADERS_B,
    ) as rqb:
        assert rqb.status == 200
        assert [i["id"] for i in (await rqb.json())["payload"]["items"]] == [str(doc_b)]

    unknown = uuid4()
    for hdrs, foreign in ((HEADERS_A, doc_b), (HEADERS_B, doc_a)):
        for p_foreign, p_unknown in (
            (f"/v1/files/documents/{foreign}", f"/v1/files/documents/{unknown}"),
            (
                f"/v1/files/documents/{handle_of(foreign)}",
                f"/v1/files/documents/{handle_of(unknown)}",
            ),
            (
                f"/v1/files/documents/{foreign}/revisions",
                f"/v1/files/documents/{unknown}/revisions",
            ),
            (
                f"/v1/files/documents/{foreign}/revisions/1",
                f"/v1/files/documents/{unknown}/revisions/1",
            ),
        ):
            async with http.get(f"{base}{p_foreign}", headers=hdrs) as rf:
                bf = await rf.json()
                sf = rf.status
            async with http.get(f"{base}{p_unknown}", headers=hdrs) as ru:
                bu = await ru.json()
                su = ru.status
            assert sf == su == 200
            assert bf["outcome"] == "nothing_found"
            assert json.dumps(_strip_volatile(bf), sort_keys=True) == json.dumps(
                _strip_volatile(bu), sort_keys=True,
            )

    # Open room gives nobody its documents; creator (Alice) still reads hers.
    async with http.get(f"{base}/v1/files/documents/{doc_open}", headers=HEADERS_B) as r_open_b:
        assert (await r_open_b.json())["outcome"] == "nothing_found"
    async with http.get(f"{base}/v1/files/documents/{doc_open}", headers=HEADERS_A) as r_open_a:
        open_body = await r_open_a.json()
        assert open_body["outcome"] == "ok"
        assert open_body["payload"]["id"] == str(doc_open)
        assert open_body["payload"]["room"] is None


async def _assert_literal_query_and_keto_outage(
    http: aiohttp.ClientSession,
    base: str,
    *,
    doc_a: UUID,
    planted: str,
    keto_container: str,
    caplog: pytest.LogCaptureFixture,
    metrics: Metrics,
    exporter: InMemorySpanExporter,
) -> None:
    with caplog.at_level(logging.DEBUG):
        async with http.post(
            f"{base}/v1/files/queries",
            json={"collection": "documents", "words": f"% {planted}"},
            headers=HEADERS_A,
        ) as rq:
            assert rq.status == 200
            q_items = (await rq.json())["payload"]["items"]
            assert [i["id"] for i in q_items] == [str(doc_a)]

    assert planted not in caplog.text
    assert planted not in metrics.render()
    for sp in exporter.get_finished_spans():
        assert planted not in sp.name
        for k, v in (sp.attributes or {}).items():
            assert planted not in str(k) and planted not in str(v)

    # Keto stopped: 503 for every documents route, never an empty list.
    _docker("stop", keto_container)
    for method, path, payload in (
        ("GET", "/v1/files/documents", None),
        ("GET", "/v1/files/documents?state=archived", None),
        ("POST", "/v1/files/queries", {"collection": "documents", "words": "Room"}),
        ("GET", f"/v1/files/documents/{doc_a}", None),
        ("GET", f"/v1/files/documents/{handle_of(doc_a)}", None),
        ("GET", f"/v1/files/documents/{doc_a}/revisions", None),
        ("GET", f"/v1/files/documents/{doc_a}/revisions/1", None),
    ):
        async with http.request(method, f"{base}{path}", json=payload, headers=HEADERS_A) as r503:
            assert r503.status == 503, f"{method} {path}"
            body_503 = await r503.json()
            assert body_503["outcome"] == "unavailable"
            assert body_503["payload"] is None


async def test_documents_reads_isolation_open_room_literal_query_and_keto_outage(
    clean_pg_url: str,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = create_sql_engine(clean_pg_url)
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "_TRACER_PROVIDER", provider)

    try:
        with ory_stack() as stack:
            bindings = SqlBindingStore(engine)
            statements = SqlStatementRecord(engine)
            store = SqlDocumentStore(engine)
            sessions = FakeSessionAuthority()
            topology = FakeTopologySource(
                rooms={
                    SCOPE_A.id: (UNIT.id, False),
                    SCOPE_B.id: (UNIT.id, False),
                    SCOPE_OPEN.id: (UNIT.id, False),
                },
                units={UNIT.id},
            )
            await _register(
                bindings, sessions, person_id="alice", display_name="Alice", token=TOKEN_A,
            )
            await _register(
                bindings, sessions, person_id="bob", display_name="Bob", token=TOKEN_B,
            )
            await bindings.set_membership(
                person_id="alice", scope=SCOPE_A, member=True, source="authored",
            )
            await bindings.set_membership(
                person_id="bob", scope=SCOPE_B, member=True, source="authored",
            )
            await bindings.set_membership(
                person_id="bob", scope=SCOPE_OPEN, member=True, source="authored",
            )

            async with aiohttp.ClientSession() as http:
                keto = KetoClient(http, read_url=stack.keto_read, write_url=stack.keto_write)
                authority = AuthorityService(bindings, statements, KetoGrantStore(keto), topology)
                out = await statements.change(
                    add=(
                        Statement(Identity("alice"), Action.VIEW, ADDR_A, Effect.ALLOW, authored()),
                        Statement(Identity("bob"), Action.VIEW, ADDR_B, Effect.ALLOW, authored()),
                        Statement(ANYONE, Action.VIEW, ADDR_OPEN, Effect.ALLOW, authored()),
                    ),
                    operation_id="op-seed-rooms",
                )
                assert out.status is OutcomeStatus.COMPLETE
                assert (await authority.publish()).status is OutcomeStatus.COMPLETE

                planted = "cedar_velvet_8821"
                doc_a, doc_a_decoy, doc_b, doc_open = uuid4(), uuid4(), uuid4(), uuid4()
                await store.create(
                    document_id=doc_a, platform=ROOM_A[0], conversation_id=ROOM_A[1],
                    created_by="alice", revision=_rev("Room A Doc", text=f"50% {planted} alpha"),
                )
                await store.create(
                    document_id=doc_a_decoy, platform=ROOM_A[0], conversation_id=ROOM_A[1],
                    created_by="alice", revision=_rev("Room A Decoy", text="50X cedarXvelvetX8821"),
                )
                await store.create(
                    document_id=doc_b, platform=ROOM_B[0], conversation_id=ROOM_B[1],
                    created_by="bob", revision=_rev("Room B Doc", text=f"50% {planted} beta"),
                )
                await store.create(
                    document_id=doc_open, platform=ROOM_OPEN[0], conversation_id=ROOM_OPEN[1],
                    created_by="alice", revision=_rev("Open Room Doc"),
                )

                metrics = Metrics()
                labels = {ROOM_A: "North", ROOM_B: "South", ROOM_OPEN: "Public"}
                readers = managed_readers(
                    (ROOM_A, ROOM_B, ROOM_OPEN), bindings=bindings, topology=topology,
                    authority=authority, unit=UNIT.id)
                door = build_public_door(
                    routes=public_routes(
                        bindings=bindings,
                        sessions=sessions,
                        documents=store,
                        document_readers=readers,
                        topology=topology,
                        authority=authority,
                        room_label=lambda p, c: labels.get((p, c), ""),
                    ),
                    metrics=metrics,
                    bindings=bindings,
                    sessions=sessions,
                )
                runner = await serve(door, 0, host="127.0.0.1")
                try:
                    base = f"http://127.0.0.1:{runner.addresses[0][1]}"
                    await _assert_isolation_and_open_room(
                        http, base, doc_a=doc_a, doc_a_decoy=doc_a_decoy,
                        doc_b=doc_b, doc_open=doc_open, planted=planted,
                    )
                    await _assert_literal_query_and_keto_outage(
                        http, base, doc_a=doc_a, planted=planted,
                        keto_container=stack.containers[0], caplog=caplog,
                        metrics=metrics, exporter=exporter,
                    )
                finally:
                    await runner.cleanup()
    finally:
        provider.shutdown()
        await engine.dispose()


async def _assert_blob_reads_and_keto_outage(
    http: aiohttp.ClientSession,
    base: str,
    *,
    doc_a: UUID,
    doc_b: UUID,
    doc_shared: UUID,
    sha_v1: str,
    sha_v2: str,
    sha_b: str,
    png: bytes,
    jpeg: bytes,
    statements: SqlStatementRecord,
    authority: AuthorityService,
    keto_container: str,
) -> None:
    # Minted keys come from 4a detail payloads (current and earlier revision).
    async with http.get(f"{base}/v1/files/documents/{doc_a}", headers=HEADERS_A) as r_doc:
        assert r_doc.status == 200
        key_v2 = (await r_doc.json())["payload"]["blobs"][0]["key"]
    async with http.get(
        f"{base}/v1/files/documents/{doc_a}/revisions/1", headers=HEADERS_A,
    ) as r_rev1:
        assert r_rev1.status == 200
        key_v1 = (await r_rev1.json())["payload"]["blobs"][0]["key"]

    # Current and earlier-revision pictures served with sniffed types and security headers.
    for key, data, media_type, sha in (
        (key_v2, jpeg, "image/jpeg", sha_v2),
        (key_v1, png, "image/png", sha_v1),
    ):
        async with http.get(f"{base}/v1/files/blobs/{key}", headers=HEADERS_A) as r_ok:
            assert r_ok.status == 200
            assert r_ok.content_type == media_type
            assert r_ok.headers["ETag"] == f'"{sha}"'
            assert r_ok.headers["Cache-Control"] == "private, no-store"
            assert r_ok.headers["X-Content-Type-Options"] == "nosniff"
            assert await r_ok.read() == data

    # Matching If-None-Match -> 304 for Alice; 404 (never 304) for Bob.
    async with http.get(
        f"{base}/v1/files/blobs/{key_v1}",
        headers={**HEADERS_A, "If-None-Match": f'"{sha_v1}"'},
    ) as r304:
        assert r304.status == 304 and await r304.read() == b""
    async with http.get(
        f"{base}/v1/files/blobs/{key_v1}",
        headers={**HEADERS_B, "If-None-Match": f'"{sha_v1}"'},
    ) as r_bob_inm:
        assert r_bob_inm.status == 404
        assert (await r_bob_inm.json())["outcome"] == "nothing_found"

    # Room isolation & cross-document hash check: identical 404 envelopes.
    baselines: list[str] = []
    for key in (
        encode_blob_key(doc_b, sha_b),
        encode_blob_key(doc_a, sha_b),
        encode_blob_key(uuid4(), sha_v1),
        "bad-key",
    ):
        async with http.get(f"{base}/v1/files/blobs/{key}", headers=HEADERS_A) as r404:
            assert r404.status == 404
            assert r404.headers["Cache-Control"] == "no-store"
            body = await r404.json()
            assert body["outcome"] == "nothing_found"
            baselines.append(json.dumps(_strip_volatile(body), sort_keys=True))
    assert len(set(baselines)) == 1

    # Live Keto revocation hides a room-shared picture on the next read.
    key_shared = encode_blob_key(doc_shared, sha_v1)
    async with http.get(f"{base}/v1/files/blobs/{key_shared}", headers=HEADERS_A) as r_pre:
        assert r_pre.status == 200 and await r_pre.read() == png
    out = await statements.change(
        add=(Statement(Identity("alice"), Action.VIEW, ADDR_A, Effect.DENY, authored()),),
        operation_id="op-revoke-alice-blob-room",
    )
    assert out.status is OutcomeStatus.COMPLETE
    assert (await authority.publish()).status is OutcomeStatus.COMPLETE
    async with http.get(f"{base}/v1/files/blobs/{key_shared}", headers=HEADERS_A) as r_post:
        assert r_post.status == 404 and (await r_post.json())["outcome"] == "nothing_found"

    # Keto stopped: 503 unavailable, never 404.
    _docker("stop", keto_container)
    async with http.get(f"{base}/v1/files/blobs/{key_v1}", headers=HEADERS_A) as r503:
        assert r503.status == 503
        assert r503.headers["Cache-Control"] == "no-store"
        body_503 = await r503.json()
        assert body_503["outcome"] == "unavailable" and body_503["payload"] is None


async def test_documents_blobs_isolation_earlier_revision_etag_and_keto_outage(
    clean_pg_url: str,
) -> None:
    engine = create_sql_engine(clean_pg_url)
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
    jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 16
    webp = b"RIFF\x10\x00\x00\x00WEBP" + b"\x00" * 16
    try:
        with ory_stack() as stack:
            bindings = SqlBindingStore(engine)
            statements = SqlStatementRecord(engine)
            store = SqlDocumentStore(engine)
            blobs = FakeBlobStore()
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
            await bindings.set_membership(
                person_id="alice", scope=SCOPE_A, member=True, source="authored",
            )
            await bindings.set_membership(
                person_id="bob", scope=SCOPE_B, member=True, source="authored",
            )
            async with aiohttp.ClientSession() as http:
                keto = KetoClient(http, read_url=stack.keto_read, write_url=stack.keto_write)
                authority = AuthorityService(bindings, statements, KetoGrantStore(keto), topology)
                out = await statements.change(
                    add=(
                        Statement(Identity("alice"), Action.VIEW, ADDR_A, Effect.ALLOW, authored()),
                        Statement(Identity("bob"), Action.VIEW, ADDR_B, Effect.ALLOW, authored()),
                    ),
                    operation_id="op-seed-blob-keto",
                )
                assert out.status is OutcomeStatus.COMPLETE
                assert (await authority.publish()).status is OutcomeStatus.COMPLETE

                sha_v1 = await blobs.put(data=png)
                sha_v2 = await blobs.put(data=jpeg)
                sha_b = await blobs.put(data=webp)
                doc_a, doc_b, doc_shared = uuid4(), uuid4(), uuid4()
                await store.create(
                    document_id=doc_a, platform=ROOM_A[0], conversation_id=ROOM_A[1],
                    created_by="alice", revision=_rev("A v1", sha="1" * 64, media=(sha_v1,)),
                )
                await store.add_revision(
                    document_id=doc_a, base_revision=1,
                    revision=_rev("A v2", sha="2" * 64, media=(sha_v2,)),
                )
                await store.create(
                    document_id=doc_b, platform=ROOM_B[0], conversation_id=ROOM_B[1],
                    created_by="bob", revision=_rev("B v1", sha="3" * 64, media=(sha_b,)),
                )
                await store.create(
                    document_id=doc_shared, platform=ROOM_A[0], conversation_id=ROOM_A[1],
                    created_by="bob", revision=_rev("Shared A", sha="4" * 64, media=(sha_v1,)),
                )

                readers = managed_readers(
                    (ROOM_A, ROOM_B, ROOM_OPEN), bindings=bindings, topology=topology,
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
                    blobs=public_blobs(
                        bindings=bindings,
                        documents=store,
                        document_readers=readers,
                        topology=topology,
                        authority=authority,
                        blobs=blobs,
                    ),
                    metrics=Metrics(),
                    bindings=bindings,
                    sessions=sessions,
                )
                runner = await serve(door, 0, host="127.0.0.1")
                try:
                    base = f"http://127.0.0.1:{runner.addresses[0][1]}"
                    await _assert_blob_reads_and_keto_outage(
                        http, base, doc_a=doc_a, doc_b=doc_b, doc_shared=doc_shared,
                        sha_v1=sha_v1, sha_v2=sha_v2, sha_b=sha_b, png=png, jpeg=jpeg,
                        statements=statements, authority=authority,
                        keto_container=stack.containers[0],
                    )
                finally:
                    await runner.cleanup()
    finally:
        await engine.dispose()
