"""Integration tests: in the public door's own process no kind of work takes the threads another
needs: searches that hang, the process's default threads, and checks of files that hang."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
import yt_dlp

from nora.app import public_door
from nora.config import RustfsBlobConfig
from nora.documents import encode_blob_key
from nora.domain.documents import RevisionIn
from nora.domain.managed import room_scope_id
from nora.domain.management import Scope, ScopeKind
from tests.builders import override_config
from tests.conftest import RUSTFS_TEST_PASSWORD, RUSTFS_TEST_USER
from tests.integration.public_door_world import ROOM, UNIT, World, door_config, door_world, ory

pytestmark = pytest.mark.integration

__all__ = ["ory"]

#: More than the kernel keeps for a client that takes nothing.
PICTURE = b"\x89PNG\r\n\x1a\n" + bytes(24_000_000)


def _with_files(
    cfg: Any, monkeypatch: pytest.MonkeyPatch, rustfs_client: Any,
) -> Any:
    """`cfg` with files read from the real store, and nothing waiting for a thread."""
    monkeypatch.setattr(public_door, "LONGEST_WAIT", 0)
    monkeypatch.setenv("DOOR_TEST_KEY", base64.b64encode(bytes(range(32))).decode())
    monkeypatch.setenv("RUSTFS_ROOT_USER", RUSTFS_TEST_USER)
    monkeypatch.setenv("RUSTFS_ROOT_PASSWORD", RUSTFS_TEST_PASSWORD)
    return override_config(cfg, {
        "identity.managed.timeout_seconds": 10.0,  # a busy machine, not an outage
        "media.enabled": True, "media.encryption_key_env": "DOOR_TEST_KEY",
        "media.rustfs": RustfsBlobConfig(
            enabled=True, bucket="door-threads", endpoint=rustfs_client.meta.endpoint_url),
    })


@contextmanager
def _default_threads_held() -> Iterator[None]:
    """Every default thread of the process is busy until the block ends."""
    end, loop = threading.Event(), asyncio.get_running_loop()
    for _ in range(64):  # more than the default executor ever has
        loop.run_in_executor(None, end.wait)
    try:
        yield
    finally:
        end.set()


class _Held:
    """The door's client of the store, whose reads of whole files hang until `end`."""

    def __init__(self, s3: Any) -> None:
        self._s3, self.exceptions, self.meta = s3, s3.exceptions, s3.meta
        self.head_object, self.close = s3.head_object, s3.close
        self.began, self.end = threading.Semaphore(0), threading.Event()

    def get_object(self, **asked: Any) -> Any:
        if "Range" not in asked:
            self.began.release()
            self.end.wait()
        return self._s3.get_object(**asked)


async def _picture(world: World, data: bytes = PICTURE) -> str:
    """The path of a picture stored in the object store and named by a document in the room."""
    store: Any = world.process.parts.shared.blobs
    store.ensure_bucket()
    sha, document = await store.put(data=data), uuid.uuid4()
    await world.process.parts.documents.create(
        document_id=document, platform=ROOM[0], conversation_id=ROOM[1],
        created_by=world.person, revision=RevisionIn(
            title="Picture", text="Picture", sha256="b" * 64, media=(sha,), written_by="tag:1",
            spec={"version": 1, "root": {"type": "Page", "props": {"title": "Picture"},
                                         "children": []}}))
    return f"{world.base}/v1/files/blobs/{encode_blob_key(document, sha)}"


async def test_with_every_search_thread_held_a_person_and_a_file_are_still_read(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str, rustfs_client: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    began, end = threading.Semaphore(0), threading.Event()

    def _hangs(_self: Any, _url: str, *, download: bool) -> None:
        began.release()
        end.wait()

    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info", _hangs)
    cfg = _with_files(door_config(
        example_config, tmp_path, ory, pool_size=8, statement_timeout_seconds=30.0),
        monkeypatch, rustfs_client)

    async def _search(world: World) -> tuple[int, str]:
        asked = {"collection": "songs", "unit": UNIT, "words": "generated"}
        async with world.http.post(f"{world.base}/v1/music/queries", json=asked,
                                   headers=world.headers) as resp:
            return resp.status, (await resp.json())["outcome"]

    async with door_world(cfg, clean_pg_url) as world:
        await world.process.parts.shared.managed.bindings.set_membership(
            person_id=world.person, scope=Scope(ScopeKind.ROOM, room_scope_id(*ROOM)),
            member=True, source="authored")
        picture = await _picture(world)
        searches = [asyncio.ensure_future(_search(world)) for _ in range(40)]
        try:
            async with asyncio.timeout(30):  # a guard against a hang, not a bar
                refused = held = 0  # A thread starts its search in its own time.
                while (refused, held) != (40 - public_door.SEARCH_THREADS,
                                          public_door.SEARCH_THREADS):
                    await asyncio.sleep(0.05)
                    refused = sum(s.done() for s in searches)
                    held += began.acquire(blocking=False)
                assert not began.acquire(blocking=False)

                status, sessions = await world.get("/v1/management/sessions",
                                                   headers=world.headers)
                assert (status, sessions["outcome"]) == (200, "ok")
                assert await asyncio.get_running_loop().getaddrinfo("localhost", 80)
                async with world.http.get(picture, headers=world.headers) as resp:
                    assert (resp.status, await resp.read()) == (200, PICTURE)
        finally:
            end.set()
        answers = await asyncio.gather(*searches)

    assert sorted(answers) == ([(200, "ok")] * public_door.SEARCH_THREADS
                               + [(503, "unavailable")] * (40 - public_door.SEARCH_THREADS))


async def test_a_file_is_checked_and_sent_with_every_default_thread_held(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str, rustfs_client: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _with_files(door_config(
        example_config, tmp_path, ory, pool_size=8, statement_timeout_seconds=30.0),
        monkeypatch, rustfs_client)
    async with door_world(cfg, clean_pg_url) as world:
        picture = await _picture(world)
        assert (await world.get("/v1/files/documents", headers=world.headers))[0] == 200
        async with asyncio.timeout(30):  # a guard against a hang, not a bar
            with _default_threads_held():
                async with world.http.get(picture, headers=world.headers) as resp:
                    assert (resp.status, await resp.read()) == (200, PICTURE)


async def test_a_running_download_goes_on_with_every_check_thread_held(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str, rustfs_client: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _with_files(door_config(
        example_config, tmp_path, ory, pool_size=8, statement_timeout_seconds=30.0),
        monkeypatch, rustfs_client)
    asked_at_once = public_door.FILE_THREADS + public_door.CHECK_THREADS

    async def _status(world: World, path: str) -> int:
        async with world.http.get(path, headers=world.headers) as resp:
            await resp.read()
            return resp.status

    async with door_world(cfg, clean_pg_url) as world:
        running = await _picture(world)
        others = [await _picture(world, PICTURE[:1000 + n]) for n in range(asked_at_once)]
        store: Any = world.process.parts.shared.blobs
        assert store._s3.meta.config.max_pool_connections >= asked_at_once
        async with asyncio.timeout(60), world.http.get(  # a guard against a hang, not a bar
                running, headers=world.headers) as download:
            assert download.status == 200
            held = store._s3 = _Held(store._s3)
            asking = [asyncio.ensure_future(_status(world, other)) for other in others]
            try:
                refused = 0
                while refused < public_door.FILE_THREADS:
                    await asyncio.sleep(0.05)
                    refused = sum(a.done() for a in asking)
                for _ in range(public_door.CHECK_THREADS):
                    assert held.began.acquire(blocking=False)
                assert not held.began.acquire(blocking=False)

                whole = await download.read()
            finally:
                held.end.set()
            statuses = sorted(await asyncio.gather(*asking))
    assert hashlib.sha256(whole).digest() == hashlib.sha256(PICTURE).digest()
    assert statuses == [200] * public_door.CHECK_THREADS + [503] * public_door.FILE_THREADS
