"""A photo Nora holds but cannot read just now is `unavailable` to the tools that make something
from it, and only one that is not there is `nothing_found`."""

from __future__ import annotations

import hashlib
from typing import Any

import pytest

from nora.domain.media import MediaBlob
from nora.obs.logging import bind_tag_id
from nora.testing import FakeBlobStore, FakeMediaObjectStore, FakeRecordStore
from tests.unit.test_canonical_self_reference import (
    HERE,
    SELF_SHA,
    _post,
    _ResolvingGenerator,
    _tool,
    persons,
)
from tests.unit.test_video_generation import _tool_rig

__all__ = ["persons"]

PHOTO = b"a photo sent here"
SHA = hashlib.sha256(PHOTO).hexdigest()


async def _away(*_: Any, **__: Any) -> Any:
    raise ConnectionError("the store does not answer")


async def _image(persons: Any, *, code: str = SHA[:6], **broken: Any) -> dict[str, Any]:
    store, blobs = FakeRecordStore(), FakeBlobStore()
    await blobs.put(data=PHOTO)
    await _post(store, HERE, MediaBlob(sha256=SHA, media_type="image/png", size=len(PHOTO)))
    call = _tool(persons, **{
        "store": store, "media_store": FakeMediaObjectStore(), "blob_store": blobs,
        "generator": _ResolvingGenerator(), **broken})
    out: dict[str, Any] = await call(prompt="edit", reference_images=[code])
    return out


async def test_a_photo_the_store_does_not_give_is_unavailable_to_image_create(
        persons, monkeypatch):
    assert (await _image(persons))["status"] == "ok", "the control"
    assert (await _image(persons, blob_store=FakeBlobStore()))["status"] == "nothing_found"
    monkeypatch.setattr(FakeBlobStore, "get", _away)
    out = await _image(persons)
    assert out["status"] == "unavailable" and "can't say whether I have it" in out["note"]


async def test_a_photo_the_store_does_not_give_is_unavailable_to_video_create(monkeypatch):
    (call, sha), starter, _ = await _tool_rig(refs=True)
    bind_tag_id("tag-v")
    assert (await call(prompt="her waving", reference="ab" * 32))["status"] == "nothing_found"
    monkeypatch.setattr(FakeBlobStore, "get", _away)
    out = await call(prompt="her waving", reference=sha[:6])
    assert out["status"] == "unavailable" and "can't say whether I have it" in out["note"]
    assert starter.calls == []


@pytest.mark.parametrize("broken", ["the chat", "the revocations", "the index", "no store"])
async def test_no_other_failed_read_says_that_the_photo_is_not_there(
        persons, monkeypatch, broken):
    if broken == "the chat":
        monkeypatch.setattr(FakeRecordStore, "recent", _away)
    if broken == "the index":
        monkeypatch.setattr(FakeMediaObjectStore, "get", _away)
    out = await _image(
        persons, code=SELF_SHA if broken == "the index" else SHA[:6],
        **({"media_store": FakeMediaObjectStore(fail=True)} if broken == "the revocations"
           else {"blob_store": None} if broken == "no store" else {}))
    assert out["status"] == "unavailable"
