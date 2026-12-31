"""Web tests for `GET /v1/files/blobs/{key}` on Nora's public v1 API door."""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest

from nora.app.api import build_public_door, public_routes
from nora.app.blobs_api import public_blobs
from nora.documents import encode_blob_key
from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
)
from nora.domain.api import (
    Caller,
    CallerKind,
    ContractName,
    Read,
    ReadOutcome,
    encode_cursor,
)
from nora.domain.api import Scope as ApiScope
from nora.domain.api import ScopeKind as ApiScopeKind
from nora.domain.authentication import PersonSession
from nora.domain.documents import RevisionIn, handle_of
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
from nora.domain.rollup import room_key
from nora.obs.metrics import Metrics
from nora.people import AuthorityService
from nora.testing import FakeBlobStore, FakeDocumentStore
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore, FakeTopologySource
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord
from nora.web.v1 import BlobPayload, BlobRoute, build_door
from tests.web.document_readers import managed_pages, managed_readers

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
EXPIRES = NOW + timedelta(hours=24)

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 16
GIF = b"GIF89a" + b"\x00" * 16
WEBP = b"RIFF\x10\x00\x00\x00WEBP" + b"\x00" * 16
SVG = b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>"
HTML = b"<!doctype html><script>alert(1)</script>"

UNIT = Scope(ScopeKind.UNIT, "family")
ROOM_A = ("signal", "room-a")
ROOM_B = ("signal", "room-b")
SCOPE_A = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_A))
SCOPE_B = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_B))
ADDR_A = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/room-a")
ADDR_B = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/room-b")

TOKEN_A = "synthetic-blob-token-a-001"  # noqa: S105 — synthetic test fixture
TOKEN_B = "synthetic-blob-token-b-001"  # noqa: S105 — synthetic test fixture
HEADERS_A = {"Authorization": f"Bearer {TOKEN_A}"}
HEADERS_B = {"Authorization": f"Bearer {TOKEN_B}"}


def _rev(title: str, *, sha: str = "1" * 64, media: tuple[str, ...] = ()) -> RevisionIn:
    return RevisionIn(
        title=title,
        spec={"version": 1, "root": {"type": "Page", "props": {"title": title}, "children": []}},
        text=title,
        sha256=sha,
        media=media,
        written_by="tag:1",
    )


def _strip_volatile(body: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in body.items() if k not in {"when", "trace"}}


class _FailingBlobStore(FakeBlobStore):
    async def get(self, *, key: str) -> bytes | None:
        raise OSError("synthetic-blob-disk-failure")


class _HookedBlobStore(FakeBlobStore):
    def __init__(self, *, after_get: Callable[[str], Awaitable[None]]) -> None:
        super().__init__()
        self._after_get = after_get
        self.reads = 0

    async def get(self, *, key: str) -> bytes | None:
        data = await super().get(key=key)
        self.reads += 1
        await self._after_get(key)
        return data


class _FailingDocStore(FakeDocumentStore):
    async def get_visible(self, **kwargs: Any) -> Any:
        raise RuntimeError("synthetic-doc-store-down")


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
            person_id=person_id, lifecycle=PersonLifecycle.ACTIVE, display_name=display_name,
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


def room_ref(platform: str, conversation_id: str) -> str:
    """A room's opaque id, as the reads of rooms give it."""
    return room_handle(room_key(platform, conversation_id))


async def _setup_world(
    *,
    blob_store: Any = "default",
    doc_store: FakeDocumentStore | None = None,
    grant_store: FakeGrantStore | None = None,
    metrics: Metrics | None = None,
    exports: Any = None,
) -> tuple[Any, ...]:
    bindings = FakeBindingStore()
    sessions = FakeSessionAuthority()
    statements = FakeStatementRecord()
    grants = grant_store if grant_store is not None else FakeGrantStore()
    topology = FakeTopologySource(
        rooms={SCOPE_A.id: (UNIT.id, False), SCOPE_B.id: (UNIT.id, False)},
        units={UNIT.id},
    )
    authority = AuthorityService(bindings, statements, grants, topology)
    store = doc_store if doc_store is not None else FakeDocumentStore()
    blobs: Any = FakeBlobStore() if blob_store == "default" else blob_store
    labels = {ROOM_A: "Kitchen", ROOM_B: "Workshop"}
    await _register(bindings, sessions, person_id="alice", display_name="Alice", token=TOKEN_A)
    await _register(bindings, sessions, person_id="bob", display_name="Bob", token=TOKEN_B)
    await bindings.set_membership(person_id="alice", scope=SCOPE_A, member=True, source="authored")
    await bindings.set_membership(person_id="bob", scope=SCOPE_B, member=True, source="authored")
    out = await statements.change(
        add=(
            Statement(Identity("alice"), Action.VIEW, ADDR_A, Effect.ALLOW, authored()),
            Statement(Identity("bob"), Action.VIEW, ADDR_B, Effect.ALLOW, authored()),
        ),
        operation_id="op-seed-blob-rooms",
    )
    assert out.status is OutcomeStatus.COMPLETE
    assert (await authority.publish()).status is OutcomeStatus.COMPLETE
    readers = managed_readers(
        (ROOM_A, ROOM_B), bindings=bindings, topology=topology, authority=authority, unit=UNIT.id)
    pages = managed_pages(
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
            room_label=lambda p, c: labels.get((p, c), ""),
            primary_room=lambda _platform, own: own,
            exports=exports,
            own_clearances=pages,
        ),
        blobs=public_blobs(
            bindings=bindings,
            documents=store,
            document_readers=readers,
            topology=topology,
            authority=authority,
            blobs=blobs,
            exports=exports,
            own_clearances=pages,
        ),
        metrics=door_metrics,
        bindings=bindings,
        sessions=sessions,
    )
    return app, store, blobs, grants, authority, door_metrics


def _stable_headers(resp: Any) -> list[tuple[str, str]]:
    return sorted((k.lower(), v) for k, v in resp.headers.items() if k.lower() != "date")


async def test_contract_document_matches_router_and_rejects_invalid_registrations(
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
    assert ("get", "/v1/files/blobs/{key}") in doc_pairs
    assert set(doc["paths"]["/v1/files/blobs/{key}"]) == {"get"}

    blob_op = doc["paths"]["/v1/files/blobs/{key}"]["get"]
    assert blob_op["x-nora-kind"] == "blob"
    assert blob_op["x-nora-contract"] == "files"
    assert blob_op["x-nora-collection"] == "blobs"
    assert blob_op["x-nora-callers"] == ["person"]
    assert blob_op["x-nora-outcomes"] == ["ok", "nothing_found", "unavailable"]
    assert set(blob_op["responses"]["200"]["content"]) == {
        "image/png", "image/jpeg", "image/gif", "image/webp",
    }

    assert (await client.get("/v1/files/blobs/any-key")).status == 401
    bad_qs = await client.get("/v1/files/blobs/any-key?extra=1", headers=HEADERS_A)
    assert bad_qs.status == 400

    async def _noop(_caller: Caller, _key: str) -> Read[BlobPayload]:
        return Read(
            outcome=ReadOutcome.NOTHING_FOUND,
            payload=None,
            observed_at=NOW,
            source="test.blobs",
            scope=ApiScope(ApiScopeKind.SELF),
        )

    person_only = BlobRoute(
        contract=ContractName.FILES,
        stable_name="document_blobs",
        callers=frozenset({CallerKind.PERSON}),
        media_types=("image/png",),
        handler=_noop,
    )
    op_only = BlobRoute(
        contract=ContractName.FILES,
        stable_name="op_blobs",
        callers=frozenset({CallerKind.OPERATOR}),
        media_types=("image/png",),
        handler=_noop,
    )
    # Public door refuses operator-only blob routes; build_door refuses duplicate blob routes.
    with pytest.raises(ValueError, match="person routes"):
        build_public_door(
            routes=(),
            blobs=(op_only,),
            metrics=Metrics(),
            bindings=FakeBindingStore(),
            sessions=FakeSessionAuthority(),
        )
    with pytest.raises(ValueError, match="duplicate"):
        build_door(
            routes=(),
            blobs=(person_only, person_only),
            identify=lambda _auth: Caller(kind=CallerKind.OPERATOR),
            record=lambda *_: None,
            trace_id=lambda: None,
        )


async def test_non_get_methods_and_disallowed_callers_equal_unknown_path(
    aiohttp_client: Any,
) -> None:
    app, store, blobs, *_ = await _setup_world()
    client = await aiohttp_client(app)

    sha = await blobs.put(data=PNG)
    doc_a = uuid4()
    await store.create(
        document_id=doc_a, platform=ROOM_A[0], conversation_id=ROOM_A[1],
        created_by="alice", revision=_rev("Alice Doc", media=(sha,)),
    )
    own_key = encode_blob_key(doc_a, sha)

    # Positive control: GET on own_key returns 200 with bytes.
    ok_get = await client.get(f"/v1/files/blobs/{own_key}", headers=HEADERS_A)
    assert ok_get.status == 200 and await ok_get.read() == PNG

    # HEAD, PUT, POST and DELETE on a declared blob path equal an unknown path byte for byte.
    for method in ("head", "put", "post", "delete"):
        r_unknown = await client.request(
            method, "/v1/files/does-not-exist/abc", headers=HEADERS_A,
        )
        u_body = await r_unknown.read()
        for path in (f"/v1/files/blobs/{own_key}", "/v1/files/blobs/any-key"):
            r_blob = await client.request(method, path, headers=HEADERS_A)
            b_body = await r_blob.read()
            assert r_blob.status == r_unknown.status == 404, (method, path)
            assert b_body == u_body, (method, path)
            assert _stable_headers(r_blob) == _stable_headers(r_unknown), (method, path)
            assert "allow" not in {k.lower() for k in r_blob.headers}, (method, path)
            assert "etag" not in {k.lower() for k in r_blob.headers}, (method, path)

    # Disallowed caller gets 404 identical to an unknown path for GET and every non-GET method.
    called = 0

    async def _never(_caller: Caller, _key: str) -> Read[BlobPayload]:
        nonlocal called
        called += 1
        return Read(
            outcome=ReadOutcome.NOTHING_FOUND,
            payload=None,
            observed_at=NOW,
            source="test.blobs",
            scope=ApiScope(ApiScopeKind.SELF),
        )

    person_only = BlobRoute(
        contract=ContractName.FILES,
        stable_name="document_blobs",
        callers=frozenset({CallerKind.PERSON}),
        media_types=("image/png",),
        handler=_never,
    )
    op_metrics = Metrics()
    op_app = build_door(
        routes=(),
        blobs=(person_only,),
        identify=lambda _auth: Caller(kind=CallerKind.OPERATOR),
        record=lambda c, col, o: op_metrics.inc(
            "nora_api_reads_total", contract=c, collection=col, outcome=o,
        ),
        trace_id=lambda: None,
    )
    op_client = await aiohttp_client(op_app)
    for method in ("get", "head", "put", "post", "delete"):
        r_blob = await op_client.request(method, f"/v1/files/blobs/{own_key}")
        r_unknown = await op_client.request(method, "/v1/files/missing/abc")
        assert r_blob.status == r_unknown.status == 404, method
        assert await r_blob.read() == await r_unknown.read(), method
        assert _stable_headers(r_blob) == _stable_headers(r_unknown), method
    assert called == 0


async def test_room_isolation_not_found_parity_and_detail_blobs(aiohttp_client: Any) -> None:
    app, store, blobs, *_ = await _setup_world()
    client = await aiohttp_client(app)

    sha_a = await blobs.put(data=PNG)
    sha_b = await blobs.put(data=JPEG)
    sha_svg = await blobs.put(data=SVG)
    sha_html = await blobs.put(data=HTML)
    sha_missing = "d" * 64

    doc_a, doc_b, doc_deleted, doc_bad = uuid4(), uuid4(), uuid4(), uuid4()
    await store.create(
        document_id=doc_a, platform=ROOM_A[0], conversation_id=ROOM_A[1],
        created_by="alice", revision=_rev("Alice Doc", media=(sha_a,)),
    )
    await store.create(
        document_id=doc_b, platform=ROOM_B[0], conversation_id=ROOM_B[1],
        created_by="bob", revision=_rev("Bob Doc", media=(sha_b,)),
    )
    await store.create(
        document_id=doc_deleted, platform=ROOM_A[0], conversation_id=ROOM_A[1],
        created_by="alice", revision=_rev("Deleted Doc", media=(sha_a,)),
    )
    assert await store.set_state(document_id=doc_deleted, state="deleted", set_by="alice")
    await store.create(
        document_id=doc_bad, platform=ROOM_A[0], conversation_id=ROOM_A[1],
        created_by="alice", revision=_rev("Bad Media", media=(sha_missing, sha_svg, sha_html)),
    )

    # 4a document & revision details carry `blobs: [{key, hash}]` beside `media` (by id and handle).
    expected_key_a = encode_blob_key(doc_a, sha_a)
    for ref in (str(doc_a), handle_of(doc_a)):
        detail = (await (await client.get(
            f"/v1/files/documents/{ref}", headers=HEADERS_A,
        )).json())["payload"]
        assert detail["media"] == [sha_a]
        assert detail["blobs"] == [{"key": expected_key_a, "hash": sha_a}]
        rev_detail = (await (await client.get(
            f"/v1/files/documents/{ref}/revisions/1", headers=HEADERS_A,
        )).json())["payload"]
        assert rev_detail["media"] == [sha_a]
        assert rev_detail["blobs"] == [{"key": expected_key_a, "hash": sha_a}]

    # Opaque key carries no names, rooms or titles.
    padded = expected_key_a + "=" * ((4 - len(expected_key_a) % 4) % 4)
    decoded_raw = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
    for forbidden in ("alice", "Alice", "Kitchen", "room-a"):
        assert forbidden not in decoded_raw

    # Positive controls: each person reads their own room's picture.
    key_b = encode_blob_key(doc_b, sha_b)
    ok_a = await client.get(f"/v1/files/blobs/{expected_key_a}", headers=HEADERS_A)
    assert ok_a.status == 200 and await ok_a.read() == PNG
    ok_b = await client.get(f"/v1/files/blobs/{key_b}", headers=HEADERS_B)
    assert ok_b.status == 200 and await ok_b.read() == JPEG

    # Bob cannot read Alice's picture.
    bob_for_a = await client.get(f"/v1/files/blobs/{expected_key_a}", headers=HEADERS_B)
    assert bob_for_a.status == 404
    assert (await bob_for_a.json())["outcome"] == "nothing_found"

    # Every "nothing found" reason for Alice answers identically apart from when and trace.
    not_found_keys = (
        ("unknown_doc", encode_blob_key(uuid4(), sha_a)),
        ("undecodable", "not-a-valid-blob-key!!!"),
        ("whitespace_key", "%20"),
        ("wrong_version", encode_cursor({"v": 2, "d": str(doc_a), "h": sha_a})),
        ("bool_version", encode_cursor({"v": True, "d": str(doc_a), "h": sha_a})),
        ("foreign_doc", key_b),
        ("deleted_doc", encode_blob_key(doc_deleted, sha_a)),
        ("unnamed_hash_on_own_doc", encode_blob_key(doc_a, sha_b)),
        ("missing_bytes", encode_blob_key(doc_bad, sha_missing)),
        ("svg_bytes", encode_blob_key(doc_bad, sha_svg)),
        ("html_bytes", encode_blob_key(doc_bad, sha_html)),
    )
    canonical_baseline: str | None = None
    for label, key in not_found_keys:
        r = await client.get(f"/v1/files/blobs/{key}", headers=HEADERS_A)
        raw_bytes = await r.read()
        assert r.status == 404, label
        assert r.headers["Cache-Control"] == "no-store", label
        assert b"alert" not in raw_bytes, label
        body = json.loads(raw_bytes)
        assert body["outcome"] == "nothing_found", label
        assert body["payload"] is None, label
        normalized = json.dumps(_strip_volatile(body), sort_keys=True)
        if canonical_baseline is None:
            canonical_baseline = normalized
        else:
            assert normalized == canonical_baseline, f"parity mismatch for {label}"


async def test_earlier_revision_all_rasters_headers_and_if_none_match(
    aiohttp_client: Any,
) -> None:
    metrics = Metrics()
    app, store, blobs, *_ = await _setup_world(metrics=metrics)
    client = await aiohttp_client(app)

    samples = [
        ("png", PNG, "image/png"),
        ("jpeg", JPEG, "image/jpeg"),
        ("gif", GIF, "image/gif"),
        ("webp", WEBP, "image/webp"),
    ]
    shas = {name: await blobs.put(data=data) for name, data, _ in samples}

    doc_a = uuid4()
    # Revision 1 names all four rasters; revision 2 drops PNG so only rev 1 names PNG.
    await store.create(
        document_id=doc_a, platform=ROOM_A[0], conversation_id=ROOM_A[1],
        created_by="alice", revision=_rev("v1", sha="1" * 64, media=tuple(shas.values())),
    )
    await store.add_revision(
        document_id=doc_a, base_revision=1,
        revision=_rev("v2", sha="2" * 64, media=(shas["jpeg"], shas["gif"], shas["webp"])),
    )

    # Every raster, including PNG named only by rev 1, is served with sniffed type and full headers.
    for name, data, media_type in samples:
        sha = shas[name]
        key = encode_blob_key(doc_a, sha)
        resp = await client.get(f"/v1/files/blobs/{key}", headers=HEADERS_A)
        assert resp.status == 200, name
        assert resp.content_type == media_type, name
        assert resp.headers["Content-Length"] == str(len(data)), name
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        assert resp.headers["Content-Security-Policy"] == "sandbox; default-src 'none'"
        assert resp.headers["Content-Disposition"] == "inline"
        assert resp.headers["Cross-Origin-Resource-Policy"] == "same-origin"
        assert resp.headers["Cache-Control"] == "private, no-store"
        assert resp.headers["ETag"] == f'"{sha}"'
        assert await resp.read() == data

    png_sha = shas["png"]
    png_key = encode_blob_key(doc_a, png_sha)

    # Matching If-None-Match after full access check -> 304 with no body.
    r304 = await client.get(
        f"/v1/files/blobs/{png_key}",
        headers={**HEADERS_A, "If-None-Match": f'"{png_sha}"'},
    )
    assert r304.status == 304
    assert await r304.read() == b""
    assert r304.headers["ETag"] == f'"{png_sha}"'
    assert r304.headers["Cache-Control"] == "private, no-store"

    # Non-matching If-None-Match -> 200 with bytes.
    r200 = await client.get(
        f"/v1/files/blobs/{png_key}",
        headers={**HEADERS_A, "If-None-Match": '"different"'},
    )
    assert r200.status == 200 and await r200.read() == PNG

    # Disallowed viewer (Bob) with the EXACT right ETag (or *) -> 404, NEVER 304.
    for inm in (f'"{png_sha}"', f'W/"{png_sha}"', "*"):
        denied = await client.get(
            f"/v1/files/blobs/{png_key}",
            headers={**HEADERS_B, "If-None-Match": inm},
        )
        assert denied.status == 404, inm
        assert denied.headers["Cache-Control"] == "no-store"
        assert (await denied.json())["outcome"] == "nothing_found"

    assert (
        metrics.get(
            "nora_api_reads_total", contract="files", collection="blobs", outcome="ok",
        )
        == 6.0
    )
    assert (
        metrics.get(
            "nora_api_reads_total",
            contract="files",
            collection="blobs",
            outcome="nothing_found",
        )
        == 3.0
    )


async def test_one_part_of_the_bytes_is_served_only_to_whoever_may_have_them_all(
    aiohttp_client: Any,
) -> None:
    app, store, blobs, *_ = await _setup_world()
    client = await aiohttp_client(app)
    sha = await blobs.put(data=PNG)
    doc = uuid4()
    await store.create(
        document_id=doc, platform=ROOM_A[0], conversation_id=ROOM_A[1],
        created_by="alice", revision=_rev("Alice Doc", media=(sha,)),
    )
    path, size, etag = f"/v1/files/blobs/{encode_blob_key(doc, sha)}", len(PNG), f'"{sha}"'

    async def ask(headers: dict[str, str]) -> tuple[int, str | None, bytes]:
        resp = await client.get(path, headers=headers)
        return resp.status, resp.headers.get("Content-Range"), await resp.read()

    for asked, start, stop in (
        ("bytes=0-1", 0, 2), ("bytes=4-", 4, size), ("bytes=-3", size - 3, size),
        ("bytes=2-9999", 2, size), ("bytes=-9999", 0, size), ("bytes=0-", 0, size),
    ):
        got = await ask({**HEADERS_A, "Range": asked})
        assert got == (206, f"bytes {start}-{stop - 1}/{size}", PNG[start:stop]), asked
    part = await client.get(path, headers={**HEADERS_A, "Range": "bytes=0-1"})
    assert part.content_type == "image/png"
    assert part.headers["Content-Length"] == "2"
    assert part.headers["Accept-Ranges"] == "bytes"
    assert part.headers["ETag"] == etag
    assert part.headers["Cache-Control"] == "private, no-store"

    assert await ask({**HEADERS_A, "Range": f"bytes={size}-"}) == (416, f"bytes */{size}", b"")
    # What cannot be read as one part, or was kept for other bytes, is answered whole.
    for odd in ("bytes=5-2", "bytes=0-1,3-4", "bytes=-", "lines=0-1", "bytes=x-"):
        assert await ask({**HEADERS_A, "Range": odd}) == (200, None, PNG), odd
    parted = {**HEADERS_A, "Range": "bytes=0-1"}
    assert (await ask({**parted, "If-Range": etag}))[0] == 206
    assert await ask({**parted, "If-Range": '"other"'}) == (200, None, PNG)
    assert await ask({**parted, "If-Range": f"W/{etag}"}) == (200, None, PNG)
    assert (await ask({**parted, "If-None-Match": etag}))[0] == 304

    for asked in ("bytes=0-1", f"bytes={size}-"):
        status, content_range, body = await ask({**HEADERS_B, "Range": asked})
        assert (status, content_range) == (404, None), asked
        assert json.loads(body)["outcome"] == "nothing_found"


@pytest.mark.parametrize("fail_second", [False, True])
async def test_losing_access_after_bytes_read_never_releases_bytes_or_304(
    aiohttp_client: Any, fail_second: bool,
) -> None:
    grants = FakeGrantStore()
    armed = False

    async def _revoke_after_read(_key: str) -> None:
        if not armed:
            return
        if fail_second:
            grants.down = True
        else:
            grants._statements = frozenset(
                st for st in grants._statements if st.resource != ADDR_A
            )

    blobs = _HookedBlobStore(after_get=_revoke_after_read)
    app, store, _, _, authority, _ = await _setup_world(blob_store=blobs, grant_store=grants)
    client = await aiohttp_client(app)

    sha = await blobs.put(data=PNG)
    doc_id = uuid4()
    # Bob created this doc in Room A, so Alice reads it ONLY through Room A access.
    await store.create(
        document_id=doc_id, platform=ROOM_A[0], conversation_id=ROOM_A[1],
        created_by="bob", revision=_rev("Shared Picture", media=(sha,)),
    )
    key = encode_blob_key(doc_id, sha)

    # Positive control while Room A access holds.
    pos = await client.get(f"/v1/files/blobs/{key}", headers=HEADERS_A)
    assert pos.status == 200 and await pos.read() == PNG

    for extra_headers in (
        {}, {"If-None-Match": f'"{sha}"'}, {"Range": "bytes=0-3"}, {"Range": "bytes=999-"},
    ):
        grants.down = False
        armed = False
        await authority.publish()
        blobs.reads = 0
        armed = True

        resp = await client.get(
            f"/v1/files/blobs/{key}", headers={**HEADERS_A, **extra_headers},
        )
        raw = await resp.read()
        assert blobs.reads == 1, "bytes must have been read before the release check ran"
        assert PNG not in raw and PNG[:4] not in raw
        assert "Content-Range" not in resp.headers
        assert resp.headers["Cache-Control"] == "no-store"
        body = json.loads(raw)
        assert body["payload"] is None
        if fail_second:
            assert resp.status == 503
            assert body["outcome"] == "unavailable"
        else:
            assert resp.status == 404
            assert body["outcome"] == "nothing_found"


async def test_outages_and_unwired_blob_store_answer_503_never_404(
    aiohttp_client: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    # 1. Blob store failing -> 503 with envelope and no-store; key never logged.
    metrics = Metrics()
    failing_blobs = _FailingBlobStore()
    sha = await failing_blobs.put(data=PNG)
    app_fail, store_fail, *_ = await _setup_world(blob_store=failing_blobs, metrics=metrics)
    doc_fail = uuid4()
    await store_fail.create(
        document_id=doc_fail, platform=ROOM_A[0], conversation_id=ROOM_A[1],
        created_by="alice", revision=_rev("Doc", media=(sha,)),
    )
    key_fail = encode_blob_key(doc_fail, sha)
    client_fail = await aiohttp_client(app_fail)
    with caplog.at_level(logging.DEBUG):
        r_blob_down = await client_fail.get(f"/v1/files/blobs/{key_fail}", headers=HEADERS_A)
    assert r_blob_down.status == 503
    assert r_blob_down.headers["Cache-Control"] == "no-store"
    assert (await r_blob_down.json())["outcome"] == "unavailable"
    assert "synthetic-blob-disk-failure" not in caplog.text
    for rec in caplog.records:
        if rec.name.startswith("nora."):
            assert key_fail not in rec.getMessage()
    assert (
        metrics.get(
            "nora_api_reads_total",
            contract="files",
            collection="blobs",
            outcome="unavailable",
        )
        == 1.0
    )

    # 2. Blob store not wired (None) -> 503, never 404.
    app_unwired, store_unwired, *_ = await _setup_world(blob_store=None)
    doc_unwired = uuid4()
    await store_unwired.create(
        document_id=doc_unwired, platform=ROOM_A[0], conversation_id=ROOM_A[1],
        created_by="alice", revision=_rev("Doc", media=(sha,)),
    )
    client_unwired = await aiohttp_client(app_unwired)
    r_unwired = await client_unwired.get(
        f"/v1/files/blobs/{encode_blob_key(doc_unwired, sha)}", headers=HEADERS_A,
    )
    assert r_unwired.status == 503
    assert r_unwired.headers["Cache-Control"] == "no-store"
    assert (await r_unwired.json())["outcome"] == "unavailable"

    # 3. Keto down -> 503, never 404.
    app_keto, store_keto, blobs_keto, grants_keto, *_ = await _setup_world()
    sha_k = await blobs_keto.put(data=PNG)
    doc_k = uuid4()
    await store_keto.create(
        document_id=doc_k, platform=ROOM_A[0], conversation_id=ROOM_A[1],
        created_by="alice", revision=_rev("Doc", media=(sha_k,)),
    )
    grants_keto.down = True
    client_keto = await aiohttp_client(app_keto)
    r_keto = await client_keto.get(
        f"/v1/files/blobs/{encode_blob_key(doc_k, sha_k)}", headers=HEADERS_A,
    )
    assert r_keto.status == 503
    assert r_keto.headers["Cache-Control"] == "no-store"
    assert (await r_keto.json())["outcome"] == "unavailable"

    # 4. Document store failing -> 503, never 404.
    app_doc, _, blobs_doc, *_ = await _setup_world(doc_store=_FailingDocStore())
    sha_d = await blobs_doc.put(data=PNG)
    client_doc = await aiohttp_client(app_doc)
    r_doc = await client_doc.get(
        f"/v1/files/blobs/{encode_blob_key(uuid4(), sha_d)}", headers=HEADERS_A,
    )
    assert r_doc.status == 503
    assert r_doc.headers["Cache-Control"] == "no-store"
    assert (await r_doc.json())["outcome"] == "unavailable"
