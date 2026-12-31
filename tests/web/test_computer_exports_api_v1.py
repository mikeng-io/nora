"""Web tests for the `documents` `exports` collection and its bytes on Nora's public v1 door."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import unquote
from uuid import uuid4

import pytest

from nora.app.blobs_api import public_blobs
from nora.computer.app import export_reads
from nora.computer.app.export_reads import encode_export_key
from nora.domain.api import encode_cursor
from nora.domain.blobs import PIECE_BYTES, CheckedBlob, HeldBlob
from nora.domain.computer_exports import ComputerExport, file_names
from nora.domain.identity import room_handle
from nora.testing import FakeBlobStore, FakeComputerExportStore
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore
from tests.web.test_documents_blobs_api_v1 import (
    ADDR_A,
    HEADERS_A,
    HEADERS_B,
    HTML,
    PNG,
    ROOM_A,
    ROOM_B,
    SVG,
    _HookedBlobStore,
    _rev,
    _setup_world,
    room_ref,
)

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
PDF = b"%PDF-1.7\n" + b"x" * 40
CSV = b"city,price\nHK,10\n"
MP3 = b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\xff\xfb\x90\x00" * 16
LIST = "/v1/files/exports"
BLOBS = "/v1/files/blobs"


class _Files:
    """Records exports with their real bytes, as the export tool does."""

    def __init__(self, blobs: FakeBlobStore | None = None) -> None:
        self.store = FakeComputerExportStore()
        self.blobs = blobs if blobs is not None else FakeBlobStore()

    async def add(
        self, data: bytes, *, to: str = "chat", room: tuple[str, str] = ROOM_A,
        title: str = "file", path: str = "out/f", media_type: str = "application/octet-stream",
        artifact_id: str | None = None, at: int = 0, revised: bool = False,
    ) -> ComputerExport:
        row = ComputerExport(
            id=uuid4(), created_at=T0 + timedelta(minutes=at), platform=room[0],
            conversation_id=room[1], scope="ab" * 16, path=path, destination=to,
            sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data),
            media_type=media_type, title=title, tag_id="t", operation_id=uuid4(),
            artifact_id=artifact_id,
            url=f"https://nora.example.test/a/{artifact_id}" if artifact_id else None,
            revised=revised, blob_key=await self.blobs.put(data=data),
        )
        await self.store.record(row)
        return row


async def _world(aiohttp_client: Any, files: _Files, **kwargs: Any) -> Any:
    app, *_ = await _setup_world(blob_store=files.blobs, exports=files.store, **kwargs)
    return await aiohttp_client(app)


async def _payload(client: Any, path: str, headers: dict[str, str] = HEADERS_A) -> Any:
    response = await client.get(path, headers=headers)
    body = await response.json()
    assert response.status == 200, body
    return body["payload"]


async def _refused(client: Any, path: str, headers: dict[str, str] = HEADERS_A) -> str:
    """Assert nothing found (404 for a blob, else 200); return the body minus time and trace."""
    response = await client.get(path, headers=headers)
    body = await response.json()
    expected = 404 if path.startswith(BLOBS) else 200
    assert (response.status, body["outcome"], body["payload"]) == (expected, "nothing_found", None)
    assert response.headers["Cache-Control"] == "no-store"
    return json.dumps({k: v for k, v in body.items() if k not in {"when", "trace"}}, sort_keys=True)


async def test_the_list_is_the_viewers_rooms_sent_files_and_never_a_kept_one(
    aiohttp_client: Any,
) -> None:
    files = _Files()
    sent = await files.add(PDF, title="sent", at=1)
    first = await files.add(CSV, to="link", artifact_id="a1b2c3d4e5f6", title="v1", at=2)
    await files.add(CSV, to="link", artifact_id="a1b2c3d4e5f6", title="v2", at=3, revised=True)
    kept = await files.add(PNG, to="keep", title="kept", at=4)
    elsewhere = await files.add(PNG, room=ROOM_B, title="elsewhere", at=5)
    client = await _world(aiohttp_client, files)

    page = await _payload(client, LIST)
    assert [(e["title"], e["kind"]) for e in page["items"]] == [("v2", "link"), ("sent", "chat")]
    assert page["complete"] is True
    assert page["items"][1] == {
        "id": str(sent.id), "kind": "chat", "title": "sent", "media_type": sent.media_type,
        "size": len(PDF), "platform": "signal",
        "room": {"id": room_handle(":".join(ROOM_A)), "name": "Kitchen"},
        "created_at": "2026-12-01T09:01:00Z", "revised": False,
    }
    # Neither the chat id nor the workspace path is anywhere in the answer.
    assert "room-a" not in json.dumps(page) and "out/f" not in json.dumps(page)

    missing = await _refused(client, f"{LIST}/{uuid4()}")
    # A kept file, another room's file and a link addressed by its row id are all the same miss.
    for ref in (str(kept.id), str(elsewhere.id), str(first.id), "not-a-ref"):
        assert await _refused(client, f"{LIST}/{ref}") == missing, ref
    detail = await _payload(client, f"{LIST}/a1b2c3d4e5f6")
    assert (detail["title"], detail["blob"]["hash"]) == ("v2", hashlib.sha256(CSV).hexdigest())
    assert [e["title"] for e in (await _payload(client, LIST, HEADERS_B))["items"]] == [
        "elsewhere"
    ]


async def test_a_removed_member_gets_nothing_found_on_the_very_next_request(
    aiohttp_client: Any,
) -> None:
    files = _Files()
    sent = await files.add(PDF, title="sent")
    grants = FakeGrantStore()
    client = await _world(aiohttp_client, files, grant_store=grants)
    detail = await _payload(client, f"{LIST}/{sent.id}")
    blob = f"{BLOBS}/{detail['blob']['key']}"
    assert (await client.get(blob, headers=HEADERS_A)).status == 200

    grants._statements = frozenset(s for s in grants._statements if s.resource != ADDR_A)

    assert (await _payload(client, LIST))["items"] == []
    await _refused(client, f"{LIST}/{sent.id}")
    await _refused(client, blob)


async def test_one_rooms_files_and_documents_are_read_by_its_id_and_a_lost_room_is_none(
    aiohttp_client: Any,
) -> None:
    files, grants = _Files(), FakeGrantStore()
    await files.add(PDF, title="ours")
    await files.add(PDF, title="theirs", room=ROOM_B)
    app, docs, *_ = await _setup_world(
        blob_store=files.blobs, exports=files.store, grant_store=grants)
    client = await aiohttp_client(app)
    for title, by, room in (("ours", "bob", ROOM_A), ("asked elsewhere", "alice", ROOM_B)):
        await docs.create(document_id=uuid4(), platform=room[0], conversation_id=room[1],
                          created_by=by, revision=_rev(title))
    documents = "/v1/files/documents"
    assert [d["title"] for d in (await _payload(client, documents))["items"]] == ["ours"]

    ours, theirs = (room_ref(*room) for room in (ROOM_A, ROOM_B))
    search = {"collection": "documents", "words": "e", "room": theirs}
    for path in (LIST, documents):
        page = await _payload(client, f"{path}?room={ours}")
        assert [i["title"] for i in page["items"]] == ["ours"]
        # A room of somebody else's, what the viewer asked for there too, and one that does not
        # exist are the same miss.
        unknown = await _refused(client, f"{path}?room=room:unknown")
        assert await _refused(client, f"{path}?room={theirs}") == unknown
    found = await client.post("/v1/files/queries", json=search, headers=HEADERS_A)
    assert (await found.json())["outcome"] == "nothing_found"

    grants._statements = frozenset(s for s in grants._statements if s.resource != ADDR_A)
    for path in (LIST, documents):
        await _refused(client, f"{path}?room={ours}")


@pytest.mark.parametrize(("title", "plain", "own"), [
    ("行山路線.pdf", "file.pdf", "行山路線.pdf"),
    ("行山路線", "file.pdf", "行山路線.pdf"),
    ("計劃 v2.PDF", "v2.PDF", "計劃 v2.PDF"),
    ('x"; filename="evil.exe"\r\nSet-Cookie: a=b\u202efdp.',
     "x_filename_evil.exe_Set-Cookie_a_b_fdp.pdf",
     "x_; filename=_evil.exe_Set-Cookie: a=bfdp.pdf"),
    ("../../旅/etc", "etc.pdf", "旅_etc.pdf"),
    ("\u202e\r\n", "file.pdf", "file.pdf"),
    ("長" * 400, "file.pdf", "長" * 120 + ".pdf"),
    ("會議.最終版", "file.pdf", "會議.最終版.pdf"),
])
async def test_a_download_is_saved_under_its_title_in_any_script_and_never_breaks_the_header(
    aiohttp_client: Any, title: str, plain: str, own: str,
) -> None:
    files = _Files()
    sent = await files.add(PDF, title=title, path="out/report.pdf")
    client = await _world(aiohttp_client, files)
    key = (await _payload(client, f"{LIST}/{sent.id}"))["blob"]["key"]
    response = await client.get(f"{BLOBS}/{key}", headers=HEADERS_A)
    header = response.headers["Content-Disposition"]
    first, _, encoded = header.partition("; filename*=UTF-8''")
    assert first == f'attachment; filename="{plain}"'
    assert (unquote(encoded) if encoded else plain) == own
    assert header.isascii() and header.count('"') == 2 and "Set-Cookie" not in response.headers


@pytest.mark.parametrize(("name", "names"), [
    ("會議.最終版", ("file", "會議.最終版")),
    ("2025.12.報告", ("2025.12", "2025.12.報告")),
    ("計劃.tar.gz", ("tar.gz", "計劃.tar.gz")),
])
def test_only_a_type_is_the_end_of_a_name(name: str, names: tuple[str, str]) -> None:
    assert file_names(name, name) == names


async def test_access_lost_while_the_bytes_load_releases_nothing(aiohttp_client: Any) -> None:
    grants = FakeGrantStore()

    async def _revoke(_key: str) -> None:
        grants._statements = frozenset(s for s in grants._statements if s.resource != ADDR_A)

    files = _Files(_HookedBlobStore(after_get=_revoke))
    sent = await files.add(PDF)
    client = await _world(aiohttp_client, files, grant_store=grants)
    key = (await _payload(client, f"{LIST}/{sent.id}"))["blob"]["key"]

    await _refused(client, f"{BLOBS}/{key}")


@pytest.mark.parametrize(("data", "media_type", "disposition"), [
    (PNG, "image/png", "inline"),
    (MP3, "audio/mpeg", "inline"),
    (PDF, "application/pdf", "attachment"),
    (CSV, "text/csv", "attachment"),
    (SVG, "image/svg+xml", "attachment"),
    (b"\x00\x01\x02", "application/octet-stream", "attachment"),
])
async def test_bytes_are_typed_again_and_only_media_displays(
    aiohttp_client: Any, data: bytes, media_type: str, disposition: str,
) -> None:
    files = _Files()
    # The row's label lies; the answer follows the bytes.
    sent = await files.add(data, title='A "report"/2', path="out/report.csv",
                           media_type="image/png")
    client = await _world(aiohttp_client, files)
    key = (await _payload(client, f"{LIST}/{sent.id}"))["blob"]["key"]

    response = await client.get(f"{BLOBS}/{key}", headers=HEADERS_A)

    assert response.status == 200 and await response.read() == data
    assert response.content_type == media_type
    # The title itself, in RFC 6266's encoding, beside a plain name.
    assert response.headers["Content-Disposition"] == (
        f'{disposition}; filename="A_report_2.csv"; '
        "filename*=UTF-8''A%20_report_2.csv")
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Content-Security-Policy"] == "sandbox; default-src 'none'"
    assert response.headers["Cache-Control"] == "private, no-store"


async def test_a_room_lost_while_the_list_is_read_has_no_file_on_it(aiohttp_client: Any) -> None:
    files, grants = _Files(), FakeGrantStore()
    await files.add(PDF, title="ours")
    client, read = await _world(aiohttp_client, files, grant_store=grants), files.store.page_shared
    assert [e["title"] for e in (await _payload(client, LIST))["items"]] == ["ours"]

    async def then_lost(**asked: Any) -> Any:
        rows = await read(**asked)
        grants._statements = frozenset(s for s in grants._statements if s.resource != ADDR_A)
        return rows

    files.store.page_shared = then_lost  # type: ignore[method-assign]
    assert (await _payload(client, LIST))["items"] == []


async def test_wrong_hashes_pages_and_keeps_are_never_served(aiohttp_client: Any) -> None:
    files = _Files()
    sent = await files.add(PDF)
    page = await files.add(HTML, media_type="image/png")
    kept = await files.add(PNG, to="keep")
    revised = "a1b2c3d4e5f6"
    await files.add(CSV, to="link", artifact_id=revised, at=1)
    await files.add(PDF, to="link", artifact_id=revised, at=2, revised=True)
    client = await _world(aiohttp_client, files)

    def _key(ref: str, sha: str) -> str:
        return encode_cursor({"v": 1, "e": ref, "h": sha})

    assert (await client.get(f"{BLOBS}/{_key(str(sent.id), sent.sha256)}",
                             headers=HEADERS_A)).status == 200
    for key in (
        _key(str(sent.id), "0" * 64),
        _key(revised, hashlib.sha256(CSV).hexdigest()),  # an earlier revision's content
        _key(str(page.id), page.sha256),
        _key(str(kept.id), kept.sha256),
        encode_cursor({"v": 2, "e": str(sent.id), "h": sent.sha256}),
    ):
        await _refused(client, f"{BLOBS}/{key}")


async def test_bytes_that_do_not_match_their_record_are_unavailable(aiohttp_client: Any) -> None:
    files = _Files()
    sent = await files.add(PDF)
    client = await _world(aiohttp_client, files)
    key = (await _payload(client, f"{LIST}/{sent.id}"))["blob"]["key"]
    files.blobs.blobs[sent.sha256] = CSV

    response = await client.get(f"{BLOBS}/{key}", headers=HEADERS_A)

    assert response.status == 503 and (await response.json())["outcome"] == "unavailable"


async def test_an_unreadable_store_or_unchecked_access_is_unavailable(
    aiohttp_client: Any,
) -> None:
    files = _Files()
    sent = await files.add(PDF)
    grants = FakeGrantStore()
    client = await _world(aiohttp_client, files, grant_store=grants)
    key = (await _payload(client, f"{LIST}/{sent.id}"))["blob"]["key"]
    paths = (LIST, f"{LIST}/{sent.id}", f"{BLOBS}/{key}")

    for breakage in ("store", "access"):
        files.store.fail_read = breakage == "store"
        grants.down = breakage == "access"
        for path in paths:
            response = await client.get(path, headers=HEADERS_A)
            body = await response.json()
            assert (response.status, body["outcome"]) == (503, "unavailable"), (breakage, path)


async def test_a_walk_keeps_its_places_while_new_files_arrive(aiohttp_client: Any) -> None:
    files = _Files()
    for i in range(3):
        await files.add(PDF, title=f"t{i}", at=i)
    client = await _world(aiohttp_client, files)

    first = await _payload(client, f"{LIST}?limit=2")
    assert [e["title"] for e in first["items"]] == ["t2", "t1"]
    assert first["complete"] is True
    later = 60 * 24 * 365  # past the walk's start, whenever the test runs
    await files.add(PDF, title="new", at=later)
    rest = await _payload(client, f"{LIST}?limit=2&cursor={first['next_cursor']}")

    assert [e["title"] for e in rest["items"]] == ["t0"]
    assert rest["complete"] is True and rest["next_cursor"] is None
    bad = await client.get(f"{LIST}?cursor=nope", headers=HEADERS_A)
    assert bad.status == 400


async def test_the_shared_blob_path_still_serves_documents_and_declares_both(
    aiohttp_client: Any,
) -> None:
    files = _Files()
    app, store, *_ = await _setup_world(blob_store=files.blobs, exports=files.store)
    client = await aiohttp_client(app)
    sha = await files.blobs.put(data=PNG)
    doc_id = uuid4()
    await store.create(
        document_id=doc_id, platform=ROOM_A[0], conversation_id=ROOM_A[1],
        created_by="alice", revision=_rev("Doc", media=(sha,)),
    )

    detail = await _payload(client, f"/v1/files/documents/{doc_id}")
    picture = await client.get(f"{BLOBS}/{detail['blobs'][0]['key']}", headers=HEADERS_A)

    assert picture.status == 200 and picture.headers["Content-Disposition"] == "inline"
    contract = await (await client.get("/v1/contract", headers=HEADERS_A)).json()
    assert LIST in contract["paths"] and f"{LIST}/{{id}}" in contract["paths"]
    declared = contract["paths"][f"{BLOBS}/{{key}}"]["get"]["responses"]["200"]["content"]
    assert {"image/png", "application/pdf", "text/csv"} <= set(declared)
    assert "text/html" not in declared


def test_exports_without_the_access_it_needs_are_refused_at_composition() -> None:
    with pytest.raises(ValueError, match="provided together"):
        public_blobs(bindings=FakeBindingStore(), exports=FakeComputerExportStore())


class _Slow:
    """A checked file whose pieces come once `come` is set."""

    def __init__(self, data: bytes) -> None:
        self._whole = HeldBlob.checked(hashlib.sha256(data).hexdigest(), data)
        self.sha256, self.size, self.head = self._whole.sha256, len(data), self._whole.head
        self.asked, self.come = asyncio.Event(), asyncio.Event()

    async def pieces(self, start: int, stop: int) -> AsyncGenerator[bytes, None]:
        self.asked.set()
        await self.come.wait()
        async for piece in self._whole.pieces(start, stop):
            yield piece


class _SlowBlobs(FakeBlobStore):
    def __init__(self) -> None:
        super().__init__()
        self.slow: dict[str, _Slow] = {}

    async def open(self, *, key: str) -> CheckedBlob | None:
        return self.slow.get(key) or await super().open(key=key)


async def test_typing_a_long_text_holds_up_only_another_long_one_and_that_one_not_for_ever(
    aiohttp_client: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(export_reads, "LONGEST_TYPE_WAIT", 0)
    blobs = _SlowBlobs()
    files = _Files(blobs)
    texts = [CSV + b"generated,1\n" * (PIECE_BYTES // 10) + b"%d" % n for n in range(3)]
    known, typing, other = [await files.add(text, path="out/r.csv") for text in texts]
    small = await files.add(CSV, path="out/r.csv")
    client = await _world(aiohttp_client, files)

    async def ask(row: ComputerExport) -> tuple[int, str]:
        key = encode_export_key(str(row.id), row.sha256)
        response = await client.get(f"{BLOBS}/{key}", headers=HEADERS_A)
        await response.read()
        return response.status, response.content_type

    assert await ask(known) == (200, "text/csv")
    slow = blobs.slow[typing.sha256] = _Slow(texts[1])
    first = asyncio.ensure_future(ask(typing))
    await slow.asked.wait()

    async with asyncio.timeout(30):  # a guard against a hang, not a bar
        assert await ask(small) == (200, "text/csv")
        assert await ask(known) == (200, "text/csv")
        assert (await ask(other))[0] == 503
    slow.come.set()

    assert await first == (200, "text/csv")
    assert await ask(other) == (200, "text/csv")
