"""`RustfsBlobStore.delete` ages an object from the LATEST moment its put
could have been. `HEAD` returns `LastModified` in whole seconds, rounded down
(measured against the `rustfs/rustfs` container: microsecond 0 on every
put), so aging from the stamp itself reads bytes as up to a second older than
they are, and deletes them before their window ends.

A stub S3 client and an injected clock: no container, no sleep.
"""

from __future__ import annotations

import asyncio
import hashlib
import threading
from datetime import UTC, datetime, timedelta

from nora.infra.blobs import RustfsBlobStore
from nora.infra.blobs.cipher import BlobCipher

KEY = "a" * 64
STAMP = datetime(2026, 10, 17, 4, 0, 0, tzinfo=UTC)


class _S3:
    def __init__(self) -> None:
        self.deleted: list[str] = []

    def head_object(self, *, Bucket: str, Key: str) -> dict:
        if Key in self.deleted:
            from botocore.exceptions import ClientError
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
        return {"LastModified": STAMP, "ETag": '"e"'}

    def delete_object(self, *, Bucket: str, Key: str, IfMatch: str) -> None:
        self.deleted.append(Key)

    def put_object(self, *, Bucket: str, Key: str, Body: bytes) -> None:
        self.put_body = Body


def _store(now: datetime) -> tuple[RustfsBlobStore, _S3]:
    s3 = _S3()
    return RustfsBlobStore(
        s3_client=s3, bucket="b", cipher=BlobCipher(bytes(range(32))), clock=lambda: now,
    ), s3


async def test_bytes_still_inside_their_window_are_kept_whatever_the_stamp_rounded_off():
    # Put at 04:00:00.9 (stamped 04:00:00); 1.5 s later they are 0.6 s old.
    store, s3 = _store(STAMP + timedelta(seconds=1.5))
    assert await store.delete(key=KEY, idle_seconds=1.0) == "kept"
    assert s3.deleted == []


async def test_bytes_past_their_window_plus_the_stamps_resolution_are_deleted():
    store, s3 = _store(STAMP + timedelta(seconds=2.01))
    assert await store.delete(key=KEY, idle_seconds=1.0) == "deleted"
    assert s3.deleted == [KEY]


async def test_put_runs_hashing_and_seal_off_the_event_loop():
    entered = threading.Event()
    release = threading.Event()
    seal_threads: list[int] = []

    class _BlockingCipher(BlobCipher):
        def seal(self, plaintext: bytes) -> bytes:
            seal_threads.append(threading.get_ident())
            entered.set()
            assert release.wait(timeout=5.0), "event loop stalled while seal ran"
            return super().seal(plaintext)

    s3 = _S3()
    store = RustfsBlobStore(
        s3_client=s3, bucket="b", cipher=_BlockingCipher(bytes(range(32))),
    )
    payload = b"hello off-thread cipher"
    put_task = asyncio.create_task(store.put(data=payload))

    # The event loop keeps turning while `seal` is blocked in the worker thread.
    turns = 0
    while not entered.is_set():
        await asyncio.sleep(0)
        turns += 1
        assert turns < 10_000

    # Schedule and run work on the loop while `seal` is still held open, then release it.
    ran_on_loop = False

    async def _loop_tick() -> None:
        nonlocal ran_on_loop
        ran_on_loop = True
        release.set()

    await asyncio.wait_for(_loop_tick(), timeout=5.0)
    key = await asyncio.wait_for(put_task, timeout=5.0)

    assert ran_on_loop
    assert seal_threads == [seal_threads[0]]
    assert seal_threads[0] != threading.get_ident()
    assert key == hashlib.sha256(payload).hexdigest()
