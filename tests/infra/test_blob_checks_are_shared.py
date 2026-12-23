"""The check of a whole file before it is first sent, through the door's own runner over a real
object store: one per file however many ask, never in the way of a download, and not begun for
clients that have left."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import AsyncIterator, Callable
from typing import Any
from uuid import uuid4

import pytest

from nora.documents import encode_blob_key
from nora.domain.blobs import PIECE_BYTES
from nora.infra.blobs import RustfsBlobStore, rustfs
from nora.infra.blobs.cipher import BlobCipher
from nora.infra.blocking import BlockingPool
from nora.obs.health import serve
from tests.infra.test_blobs_sent_in_pieces import KEY, LONG, picture
from tests.web.test_documents_blobs_api_v1 import HEADERS_A, ROOM_A, _rev, _setup_world

BUCKET = "shared-checks"


class Watched:
    """The store's client: what was asked of it, in order, each answer held while its key is."""

    def __init__(self, s3: Any) -> None:
        self._s3, self.exceptions = s3, s3.exceptions
        self.whole: list[str] = []
        self.parts: list[dict[str, Any]] = []
        self.heads: list[str] = []
        self.held: dict[str, threading.Event] = {}

    def hold(self, key: str) -> threading.Event:
        self.held[key] = threading.Event()
        return self.held[key]

    def _wait(self, key: str) -> None:
        if key in self.held:
            assert self.held[key].wait(60), "a guard against a hang, not a bar"

    def get_object(self, **asked: Any) -> Any:
        if "Range" in asked:
            self.parts.append(asked)
        else:
            self.whole.append(asked["Key"])
            self._wait(asked["Key"])
        return self._s3.get_object(**asked)

    def head_object(self, **asked: Any) -> Any:
        self.heads.append(asked["Key"])
        self._wait(asked["Key"])
        return self._s3.head_object(**asked)


async def until(true: Callable[[], bool]) -> None:
    """Wait for `true`, failing only when it seems never to come."""
    for _ in range(6000):
        if true():
            return
        await asyncio.sleep(0.005)
    pytest.fail("it never came to be")


class Door:
    """The door as `serve` runs it, its store with one thread for checks and one for pieces."""

    def __init__(self, s3: Any) -> None:
        self.s3, self.client = s3, Watched(s3)
        self.pools = [BlockingPool(name, threads=1, longest_wait=60) for name in ("part", "check")]
        self.store = RustfsBlobStore(
            s3_client=self.client, bucket=BUCKET, cipher=BlobCipher(KEY),  # type: ignore[arg-type]
            run=self.pools[0].run, run_check=self.pools[1].run)

    async def open(self) -> None:
        seed = RustfsBlobStore(s3_client=self.s3, bucket=BUCKET, cipher=BlobCipher(KEY))
        seed.ensure_bucket()
        self.seed = seed
        app, self.docs, *_, self.metrics = await _setup_world(blob_store=self.store)
        self.runner = await serve(app, 0, host="127.0.0.1")
        self.port = self.runner.addresses[0][1]

    async def close(self) -> None:
        for event in self.client.held.values():
            event.set()
        await self.runner.cleanup()
        for pool in self.pools:
            await pool.aclose()

    async def show(self, data: bytes) -> tuple[str, str]:
        sha, document = await self.seed.put(data=data), uuid4()
        await self.docs.create(
            document_id=document, platform=ROOM_A[0], conversation_id=ROOM_A[1],
            created_by="alice", revision=_rev("Picture", media=(sha,)))
        return f"/v1/files/blobs/{encode_blob_key(document, sha)}", sha

    async def ask(self, path: str) -> Client:
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port, limit=1 << 16)
        writer.write(f"GET {path} HTTP/1.1\r\nHost: door\r\nConnection: close\r\n"
                     f"Authorization: {HEADERS_A['Authorization']}\r\n\r\n".encode())
        return Client(reader, writer)

    def there(self, sha: str) -> int:
        """How many of those who wait for the check of `sha` have not left."""
        checking = self.store._checking.get(sha)
        return sum(asker() for asker in checking.askers) if checking else 0

    def counted(self, outcome: str) -> float:
        return self.metrics.get(
            "nora_api_reads_total", contract="files", collection="blobs", outcome=outcome)


class Client:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader, self.writer = reader, writer

    async def answer(self) -> tuple[int, bytes]:
        head = await self.reader.readuntil(b"\r\n\r\n")
        body = await self.reader.read()
        self.writer.close()
        return int(head.split()[1]), body

    def leave(self) -> None:
        self.writer.transport.abort()


@pytest.fixture
async def door(rustfs_client: Any) -> AsyncIterator[Door]:
    made = Door(rustfs_client)
    await made.open()
    yield made
    await made.close()


async def test_everyone_who_asks_for_a_file_awaits_its_one_check_and_one_may_leave(
    door: Door,
) -> None:
    data = picture(2 * PIECE_BYTES)
    path, sha = await door.show(data)
    let_go = door.client.hold(sha)
    clients = [await door.ask(path) for _ in range(3)]
    await until(lambda: door.there(sha) == 3)

    clients[0].leave()  # the one the check was begun for
    await until(lambda: door.there(sha) == 2)
    let_go.set()

    assert [await c.answer() for c in clients[1:]] == [(200, data)] * 2
    assert door.client.whole == [sha]
    assert len(door.client.parts) == 4, "nothing is read for the client that left"


async def test_a_caller_cancelled_in_the_shared_check_ends_it_for_nobody_else(door: Door) -> None:
    _, sha = await door.show(picture(2 * PIECE_BYTES))
    let_go = door.client.hold(sha)
    first, second = (asyncio.ensure_future(door.store.open(key=sha)) for _ in range(2))
    await until(lambda: door.there(sha) == 2)

    first.cancel()
    await asyncio.wait([first])
    let_go.set()

    assert first.cancelled() and (await second) is not None
    assert door.client.whole == [sha]


async def test_a_failed_check_fails_all_who_await_it_and_is_not_remembered(door: Door) -> None:
    data = picture(2 * PIECE_BYTES)
    path, sha = await door.show(data)
    sealed = door.s3.get_object(Bucket=BUCKET, Key=sha)["Body"].read()
    door.s3.put_object(Bucket=BUCKET, Key=sha, Body=sealed[:-1] + bytes([sealed[-1] ^ 1]))
    let_go = door.client.hold(sha)
    clients = [await door.ask(path) for _ in range(2)]
    await until(lambda: door.there(sha) == 2)
    let_go.set()

    for client in clients:
        status, body = await client.answer()
        assert (status, json.loads(body)["outcome"]) == (503, "unavailable")
    assert door.client.whole == [sha]
    door.s3.put_object(Bucket=BUCKET, Key=sha, Body=sealed)
    assert await (await door.ask(path)).answer() == (200, data)


async def test_a_check_is_not_started_once_everyone_who_waited_for_it_has_left(
    door: Door,
) -> None:
    files = [await door.show(picture(2 * PIECE_BYTES + n)) for n in range(3)]
    (first, held), (left, abandoned), (last, after) = files
    let_go = door.client.hold(held)
    running = await door.ask(first)
    await until(lambda: door.client.whole == [held])
    leaving = [await door.ask(left) for _ in range(2)]
    await until(lambda: door.there(abandoned) == 2)
    behind = await door.ask(last)
    await until(lambda: door.there(after) == 1)

    for client in leaving:
        client.leave()
    await until(lambda: door.there(abandoned) == 0)
    let_go.set()

    assert (await running.answer())[0] == 200
    assert (await behind.answer())[0] == 200
    assert door.client.whole == [held, after]


async def test_a_check_is_started_for_whoever_stays_when_the_first_who_asked_has_left(
    door: Door,
) -> None:
    (first, held), (path, sha) = [
        await door.show(picture(2 * PIECE_BYTES + n)) for n in range(2)]
    let_go = door.client.hold(held)
    running = await door.ask(first)
    await until(lambda: door.client.whole == [held])
    leaves = await door.ask(path)
    await until(lambda: door.there(sha) == 1)
    stays = await door.ask(path)
    await until(lambda: door.there(sha) == 2)

    leaves.leave()
    await until(lambda: door.there(sha) == 1)
    let_go.set()

    assert await stays.answer() == (200, picture(2 * PIECE_BYTES + 1))
    assert (await running.answer())[0] == 200


async def test_a_download_goes_on_and_a_checked_file_is_sent_while_a_check_is_held(
    door: Door,
) -> None:
    data = picture(LONG)
    path, _ = await door.show(data)
    download = await door.ask(path)
    await until(lambda: len(door.client.parts) > 0)
    other, held = await door.show(picture(100))
    let_go = door.client.hold(held)
    waiting = await door.ask(other)
    await until(lambda: door.client.whole[-1] == held)

    assert await download.answer() == (200, data)
    assert await (await door.ask(path)).answer() == (200, data)
    let_go.set()
    assert (await waiting.answer())[0] == 200


async def test_a_remembered_file_dropped_while_it_is_asked_about_is_still_sent(
    door: Door, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(rustfs, "_REMEMBERED", 1)
    (path, sha), (other, second) = [
        await door.show(picture(2 * PIECE_BYTES + n)) for n in range(2)]
    assert (await (await door.ask(path)).answer())[0] == 200
    let_go = door.client.hold(sha)
    again = asyncio.ensure_future(door.store.open(key=sha))
    await until(lambda: door.client.heads == [sha])

    # The store has one thread for this too, so the other file's check drops the entry directly.
    door.store._remember(second, await door.seed._run(door.seed._check, second))  # type: ignore[arg-type]
    assert list(door.store._checked) == [second]
    let_go.set()

    assert (await again) is not None
    assert list(door.store._checked) == [sha]
    assert (await (await door.ask(path)).answer())[0] == 200
    assert door.client.whole == [sha]
    assert other


async def test_a_checked_file_is_read_whole_once_until_it_is_stored_again(door: Door) -> None:
    data = picture(2 * PIECE_BYTES + 5)
    path, sha = await door.show(data)

    for _ in range(3):
        assert await (await door.ask(path)).answer() == (200, data)
    assert (door.client.whole, door.client.heads) == ([sha], [sha, sha])
    etag = door.s3.head_object(Bucket=BUCKET, Key=sha)["ETag"]
    assert {part["IfMatch"] for part in door.client.parts} == {etag}
    for part in door.client.parts:
        first, _, last = part["Range"].removeprefix("bytes=").partition("-")
        assert 0 <= int(last) - int(first) < PIECE_BYTES

    await door.seed.put(data=data)  # sealed anew, so what was remembered no longer opens it
    assert await (await door.ask(path)).answer() == (200, data)
    assert door.client.whole == [sha, sha]


async def test_a_download_is_counted_once_as_what_became_of_it(door: Door) -> None:
    path, sha = await door.show(picture(LONG))
    broken = await door.ask(path)
    await until(lambda: len(door.client.parts) > 1)
    door.s3.delete_object(Bucket=BUCKET, Key=sha)
    status, body = await broken.answer()
    assert status == 200 and len(body) < LONG
    await until(lambda: door.counted("broken_off") == 1)
    assert door.counted("ok") == 0

    await door.seed.put(data=picture(LONG))
    left = await door.ask(path)
    before = len(door.client.parts)
    await until(lambda: len(door.client.parts) > before + 1)
    left.leave()
    await until(lambda: door.counted("ok") == 1)

    # One that leaves while its next piece waits for a thread was not broken off by the door.
    leaves = await door.ask(path)
    before = len(door.client.parts)
    await until(lambda: len(door.client.parts) > before)
    pieces, begun, let_go = door.pools[0], threading.Event(), threading.Event()

    def _keeps_the_thread() -> None:
        begun.set()
        assert let_go.wait(60), "a guard against a hang, not a bar"

    ahead = asyncio.ensure_future(pieces.run(_keeps_the_thread))
    await until(begun.is_set)
    taking = asyncio.ensure_future(leaves.reader.read())
    await until(lambda: bool(pieces._free._waiters))
    leaves.leave()
    await asyncio.wait([taking])
    let_go.set()
    await ahead
    await until(lambda: door.counted("ok") == 2)
    assert door.counted("broken_off") == 1

    stopped = await door.ask(path)
    before = len(door.client.parts)
    await until(lambda: len(door.client.parts) > before + 1)
    await door.runner.shutdown()
    await until(lambda: door.counted("broken_off") == 2)
    assert (door.counted("ok"), door.counted("unavailable")) == (2, 0)
    stopped.leave()
