"""Files Nora stored in a bucket as her own role, read through the public door, which makes its
own client from the same settings."""

from __future__ import annotations

import base64
import hashlib
from typing import Any
from uuid import uuid4

import pytest

from nora.app import public_door
from nora.app.composition_media import _build_media_custody
from nora.config import RustfsBlobConfig
from nora.documents import encode_blob_key
from nora.domain.blobs import PIECE_BYTES
from tests.builders import override_config
from tests.unit.s3_wire import BUCKET, REGION, FakeAws, made_up_role
from tests.web.test_documents_blobs_api_v1 import (
    HEADERS_A,
    PNG,
    ROOM_A,
    _rev,
    _setup_world,
)


@pytest.fixture
def aws(monkeypatch, tmp_path) -> FakeAws:
    monkeypatch.setenv("FILES_KEY_TEST", base64.b64encode(bytes(range(32))).decode())
    return made_up_role(monkeypatch, tmp_path)


@pytest.fixture
def cfg(example_config, tmp_path) -> Any:
    return override_config(example_config, {
        "store.data_dir": tmp_path / "data", "media.encryption_key_env": "FILES_KEY_TEST",
        "media.rustfs": RustfsBlobConfig(enabled=True, region=REGION, bucket=BUCKET)})


@pytest.fixture
async def door(aws, cfg, aiohttp_client):
    """Nora's store, and a reader of one stored picture through the door over the door's own."""
    _, hers = await _build_media_custody(cfg)
    owned: list[Any] = []
    app, documents, *_ = await _setup_world(blob_store=public_door._blob_store(cfg, owned))
    client = await aiohttp_client(app)

    async def _show(data: bytes, *, stored: bool = True) -> str:
        sha = await hers.put(data=data) if stored else hashlib.sha256(data).hexdigest()
        document = uuid4()
        await documents.create(
            document_id=document, platform=ROOM_A[0], conversation_id=ROOM_A[1],
            created_by="alice", revision=_rev("Picture", media=(sha,)))
        return f"/v1/files/blobs/{encode_blob_key(document, sha)}"

    async def _get(path: str, **headers: str) -> tuple[int, bytes]:
        answer = await client.get(path, headers={**HEADERS_A, **headers})
        return answer.status, await answer.read()

    yield _show, _get
    await public_door.close_each(reversed(owned))


@pytest.mark.parametrize("size", [100, PIECE_BYTES + 9])
async def test_the_door_reads_what_nora_stored(door, size):
    show, get = door
    data = PNG + bytes(size)
    path = await show(data)
    assert await get(path) == (200, data)
    assert await get(path, Range="bytes=5-20") == (206, data[5:21])


@pytest.mark.parametrize("gone", [{"away": True}, {"refuses": True}, {"exists": False}],
                         ids=lambda gone: next(iter(gone)))
@pytest.mark.parametrize("size", [100, PIECE_BYTES + 9])
async def test_a_store_that_goes_away_is_unavailable_until_it_is_back(door, aws, gone, size):
    show, get = door
    path = await show(PNG + bytes(size))
    never = await show(PNG + b"never stored", stored=False)
    assert ((await get(path))[0], (await get(never))[0]) == (200, 404)
    was = {name: getattr(aws, name) for name in gone}
    vars(aws).update(gone)
    assert ((await get(path))[0], (await get(never))[0]) == (503, 503)
    vars(aws).update(was)
    assert ((await get(path))[0], (await get(never))[0]) == (200, 404)


def test_a_door_that_cannot_sign_in_does_not_start(aws, cfg, monkeypatch):
    monkeypatch.delenv("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI")
    with pytest.raises(public_door.PublicDoorError, match="give it a role"):
        public_door._blob_store(cfg, [])


@pytest.mark.parametrize("key", ["", "not a key"])
def test_a_door_without_the_media_key_does_not_start(aws, cfg, monkeypatch, key):
    monkeypatch.setenv("FILES_KEY_TEST", key)
    with pytest.raises(public_door.PublicDoorError, match="FILES_KEY_TEST"):
        public_door._blob_store(cfg, [])
