"""Integration test: music searches that hang in the public door's own process take no thread that
an identity read, a name lookup or a file read needs, and the ones without a thread say so."""

from __future__ import annotations

import asyncio
import base64
import threading
import uuid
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

PICTURE = b"\x89PNG\r\n\x1a\n" + bytes(2_000_000)


async def _picture(world: World) -> str:
    """The path of a picture stored in the object store and named by a document in the room."""
    store: Any = world.process.parts.shared.blobs
    store.ensure_bucket()
    sha, document = await store.put(data=PICTURE), uuid.uuid4()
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
    monkeypatch.setattr(public_door, "LONGEST_WAIT", 0)
    monkeypatch.setenv("DOOR_TEST_KEY", base64.b64encode(bytes(range(32))).decode())
    monkeypatch.setenv("RUSTFS_ROOT_USER", RUSTFS_TEST_USER)
    monkeypatch.setenv("RUSTFS_ROOT_PASSWORD", RUSTFS_TEST_PASSWORD)
    cfg = override_config(door_config(
        example_config, tmp_path, ory, pool_size=8, statement_timeout_seconds=30.0), {
        "media.enabled": True, "media.encryption_key_env": "DOOR_TEST_KEY",
        "media.rustfs": RustfsBlobConfig(
            enabled=True, bucket="door-threads", endpoint=rustfs_client.meta.endpoint_url),
    })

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
                refused = 0
                while refused < 40 - public_door.SEARCH_THREADS:
                    await asyncio.sleep(0.05)
                    refused = sum(s.done() for s in searches)
                for _ in range(public_door.SEARCH_THREADS):
                    assert began.acquire(blocking=False)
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
