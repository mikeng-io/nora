"""A file through the public door over a real object store: its bytes at the edges of the pieces,
what is sent when the stored object is not the one its key names, and what readers hold."""

from __future__ import annotations

import asyncio
import gc
import hashlib
import json
import socket
import tracemalloc
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

import pytest

from nora.documents import encode_blob_key
from nora.domain.blobs import PIECE_BYTES
from nora.infra.blobs import RustfsBlobStore
from nora.infra.blobs.cipher import NONCE_BYTES, TAG_BYTES, BlobCipher
from nora.testing import FakeComputerExportStore
from tests.web.test_computer_exports_api_v1 import _Files
from tests.web.test_documents_blobs_api_v1 import (
    HEADERS_A,
    PNG,
    ROOM_A,
    _rev,
    _setup_world,
)

BUCKET = "sent-in-pieces"
KEY = bytes(range(32))
#: More than the kernel keeps for a client that takes nothing, so the door is left holding some.
LONG = 24_000_000


def picture(size: int) -> bytes:
    return PNG + hashlib.shake_256(b"picture %d" % size).digest(size - len(PNG))


@dataclass
class Door:
    """The door over the real store, and the store's own client to spoil an object with."""

    client: Any
    docs: Any
    store: RustfsBlobStore
    s3: Any

    async def show(self, data: bytes) -> tuple[str, str]:
        """Store a picture, name it in a document; its path and its key."""
        sha = await self.store.put(data=data)
        document = uuid4()
        await self.docs.create(
            document_id=document, platform=ROOM_A[0], conversation_id=ROOM_A[1],
            created_by="alice", revision=_rev("Picture", media=(sha,)))
        return f"/v1/files/blobs/{encode_blob_key(document, sha)}", sha

    async def get(self, path: str, **headers: str) -> tuple[int, bytes]:
        resp = await self.client.get(path, headers={**HEADERS_A, **headers})
        return resp.status, await resp.read()

    def sealed(self, sha: str) -> bytes:
        return self.s3.get_object(Bucket=BUCKET, Key=sha)["Body"].read()

    def spoil(self, sha: str, sealed: bytes) -> None:
        self.s3.put_object(Bucket=BUCKET, Key=sha, Body=sealed)

    @property
    def connections(self) -> list[Any]:
        return self.client.server.runner.server.connections

    def take_nothing(self, path: str) -> socket.socket:
        """A client that asks and then reads nothing until the test does."""
        sock = socket.socket()
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 32 * 1024)
        sock.connect(("127.0.0.1", self.client.server.port))
        sock.sendall(f"GET {path} HTTP/1.1\r\nHost: door\r\n"
                     f"Authorization: {HEADERS_A['Authorization']}\r\n\r\n".encode())
        return sock

    async def stalled(self, count: int) -> None:
        """Until `count` clients are being answered and none has taken anything for a while."""
        last: list[int] = []
        same = 0
        while same < 5:
            await asyncio.sleep(0.05)
            now = [c.transport.get_write_buffer_size() for c in self.connections if c.transport]
            same = same + 1 if now == last and len(now) == count and all(now) else 0
            last = now

    async def everyone_left(self) -> None:
        for _ in range(3000):  # a guard against a hang, not a bar
            if not self.connections:
                return
            await asyncio.sleep(0.01)
        pytest.fail("a connection was never let go")


@pytest.fixture
async def door(rustfs_client: Any, aiohttp_client: Any) -> AsyncIterator[Door]:
    store = RustfsBlobStore(s3_client=rustfs_client, bucket=BUCKET, cipher=BlobCipher(KEY))
    store.ensure_bucket()
    app, docs, *_ = await _setup_world(blob_store=store)
    yield Door(await aiohttp_client(app), docs, store, rustfs_client)


def _rest(sock: socket.socket) -> tuple[dict[str, str], bytes]:
    """What the door still sends on `sock`, until it ends the connection or the file is whole."""
    sock.settimeout(30)  # a guard against an answer left open, not a bar
    got = bytearray()
    while b"\r\n\r\n" not in got:
        got += sock.recv(1 << 16)
    head, _, body = bytes(got).partition(b"\r\n\r\n")
    headers = dict(line.split(": ", 1) for line in head.decode().split("\r\n")[1:])
    parts = [body]
    try:
        while sum(map(len, parts)) < int(headers["Content-Length"]) and parts[-1]:
            parts.append(sock.recv(1 << 20))
    except ConnectionResetError:
        pass
    return headers, b"".join(parts)


@pytest.mark.parametrize("size", [
    100, PIECE_BYTES - 1, PIECE_BYTES, PIECE_BYTES + 1, 2 * PIECE_BYTES, 3 * PIECE_BYTES + 7,
])
async def test_whole_and_part_are_the_same_bytes_at_the_edges_of_the_pieces(
    door: Door, size: int,
) -> None:
    data = picture(size)
    path, _ = await door.show(data)
    edges = sorted({at for edge in range(0, size + 1, PIECE_BYTES)
                    for at in (edge - 1, edge, edge + 1, edge + 17) if 0 <= at < size} | {size - 1})

    assert await door.get(path) == (200, data)
    for first in edges:
        for last in (at for at in edges if at >= first):
            got = await door.get(path, Range=f"bytes={first}-{last}")
            assert got == (206, data[first:last + 1]), (first, last)
    assert await door.get(path, Range="bytes=-3") == (206, data[-3:])


@pytest.mark.parametrize("size", [1000, 2 * PIECE_BYTES + 5], ids=["small", "in pieces"])
async def test_a_changed_object_or_a_wrong_key_sends_nothing_of_it(
    door: Door, aiohttp_client: Any, size: int,
) -> None:
    data = picture(size)
    path, sha = await door.show(data)
    sealed = door.sealed(sha)
    assert len(sealed) == NONCE_BYTES + size + TAG_BYTES

    async def refused(why: object) -> None:
        for headers in ({}, {"Range": "bytes=0-3"}):
            status, body = await door.get(path, **headers)
            assert (status, json.loads(body)["outcome"]) == (503, "unavailable"), why

    for at in (0, NONCE_BYTES, NONCE_BYTES + size // 2, NONCE_BYTES + size - 1, len(sealed) - 1):
        door.spoil(sha, sealed[:at] + bytes([sealed[at] ^ 1]) + sealed[at + 1:])
        await refused(at)
    door.spoil(sha, sealed[:-1])
    await refused("cut short")
    door.spoil(sha, BlobCipher(bytes(32)).seal(data))
    await refused("sealed with another key")
    door.spoil(sha, BlobCipher(KEY).seal(picture(size + 1)))
    await refused("another file, whole and sealed, under this key")

    door.spoil(sha, sealed)
    assert await door.get(path) == (200, data)
    door.s3.delete_object(Bucket=BUCKET, Key=sha)
    status, body = await door.get(path)
    assert (status, json.loads(body)["outcome"]) == (404, "nothing_found")


class _SameETag:
    """The store's client, saying every object is still the one that was asked for."""

    def __init__(self, s3: Any) -> None:
        self._s3 = s3
        self.exceptions = s3.exceptions
        self.head_object = s3.head_object

    def get_object(self, *, IfMatch: str = "", **asked: Any) -> Any:
        return self._s3.get_object(**asked)


@pytest.mark.parametrize("how", ["removed", "sealed again", "other bytes, same ETag"])
async def test_an_object_that_changes_while_it_is_sent_ends_broken_off(
    door: Door, how: str,
) -> None:
    data = picture(LONG)
    path, sha = await door.show(data)
    if how == "other bytes, same ETag":
        door.store._s3 = _SameETag(door.s3)
    client = door.take_nothing(path)
    await door.stalled(1)

    if how == "removed":
        door.s3.delete_object(Bucket=BUCKET, Key=sha)
    else:
        sealed = door.sealed(sha)
        door.spoil(sha, BlobCipher(KEY).seal(data) if how == "sealed again" else
                   sealed[:NONCE_BYTES] + bytes(b ^ 1 for b in sealed[NONCE_BYTES:]))
    headers, body = await asyncio.to_thread(_rest, client)
    client.close()

    assert headers["Content-Length"] == str(LONG)
    assert 0 < len(body) < LONG
    assert body == data[:len(body)]


async def _held(readers: int, door: Door, size: int, then: Callable[[], Awaitable[None]]) -> int:
    """How many bytes the process holds more once `readers` took nothing of a file this long."""
    path, _ = await door.show(picture(size))
    assert (await door.get(path, Range="bytes=0-0"))[0] == 206
    await door.client.session.close()
    gc.collect()
    gc.disable()  # what they held is freed as they leave, not when the collector comes by
    tracemalloc.start()
    clients = [door.take_nothing(path) for _ in range(readers)]
    try:
        await door.stalled(readers)
        held = tracemalloc.get_traced_memory()[0]
        await then()
        for client in clients:
            client.close()
        await door.everyone_left()
        assert tracemalloc.get_traced_memory()[0] < PIECE_BYTES, "what they held is not freed"
    finally:
        tracemalloc.stop()
        gc.enable()
    return held


async def _nothing() -> None:
    return None


@pytest.mark.parametrize("size", [LONG // 2, LONG])
async def test_readers_that_take_nothing_hold_a_piece_each_and_free_it_when_they_leave(
    door: Door, size: int,
) -> None:
    held = await _held(8, door, size, _nothing)

    assert 0 < held < 8 * PIECE_BYTES * 1.5, held


async def test_stopping_the_door_frees_what_its_readers_held(door: Door) -> None:
    async def stopped() -> None:
        await door.client.server.runner.shutdown()
        await door.everyone_left()

    assert await _held(4, door, LONG, stopped) > 0


async def test_a_long_text_keeps_the_type_only_all_of_it_tells(
    rustfs_client: Any, aiohttp_client: Any,
) -> None:
    store = RustfsBlobStore(s3_client=rustfs_client, bucket=BUCKET, cipher=BlobCipher(KEY))
    store.ensure_bucket()
    files = _Files(store)  # type: ignore[arg-type]
    assert isinstance(files.store, FakeComputerExportStore)
    listed = json.dumps(["generated"] * (PIECE_BYTES // 8)).encode()
    assert len(listed) > PIECE_BYTES
    cut = listed[:-1]
    binary = listed + b"\xff"
    app, *_ = await _setup_world(blob_store=store, exports=files.store)
    client = await aiohttp_client(app)

    for data, media_type in ((listed, "application/json"), (cut, "text/csv"),
                             (binary, "application/octet-stream")):
        sent = await files.add(data, path="out/list.csv")
        detail = await client.get(f"/v1/files/exports/{sent.id}", headers=HEADERS_A)
        key = (await detail.json())["payload"]["blob"]["key"]
        resp = await client.get(f"/v1/files/blobs/{key}", headers=HEADERS_A)
        assert (resp.status, resp.content_type) == (200, media_type)
        assert await resp.read() == data
