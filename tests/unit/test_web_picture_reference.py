"""A picture `media_fetch` kept from a link is a reference for `image_create` in the room that
opened the link, and there alone."""

from __future__ import annotations

from dataclasses import replace

import pytest

from nora.domain.ports import ImageResult, MediaLookup
from nora.testing import FakeMediaObjectStore
from tests.media_fetch_helpers import PNG_SHA, RED_PNG, _append_image, _call, _fake_download
from tests.media_fetch_helpers import wiring as wiring

CODE = PNG_SHA[:6]


class _Generator:
    max_reference_images = 3
    max_gif_frames = 16

    def __init__(self) -> None:
        self.calls: list[tuple[int | None, list[bytes | None]]] = []

    async def generate(self, *, reference_images=None, reference_resolver=None, gif_frames=None,
                       **_) -> ImageResult:
        got = [await reference_resolver(ref.marker_code) for ref in reference_images or ()]
        self.calls.append((gif_frames, got))
        return ImageResult(status="ok", artifact="https://images.invalid/out.png")


@pytest.fixture
async def kept(wiring, monkeypatch):
    """The room g1, where a link to a picture was opened, and what makes a room's tools."""
    index, generator = FakeMediaObjectStore(), _Generator()

    def tools(room="g1", *, media=index, refs_allowed=True):
        return wiring["build_all"](conversation_id=room, media_store=media,
                                   image_generator=generator, image_refs_allowed=refs_allowed)

    await _fake_download(monkeypatch)
    out = await _call(tools()["media_fetch"], url="https://x.com/pic.png")
    assert out["code"] == CODE
    return {**wiring, "index": index, "generator": generator, "tools": tools}


async def _create(tools, **more):
    return await _call(tools["image_create"], prompt="make it dance", reference_images=[CODE],
                       **more)


@pytest.mark.parametrize("frames", [None, 6])
async def test_a_kept_web_picture_is_the_reference_of_a_still_and_of_a_gif(kept, frames):
    out = await _create(kept["tools"](), **({} if frames is None else {"gif_frames": frames}))
    assert out["status"] == "ok"
    assert kept["generator"].calls == [(frames, [RED_PNG])]
    assert "photos sent here" not in out["note"]  # nobody sent it


async def test_another_room_cannot_use_it(kept):
    assert (await _create(kept["tools"]("g2")))["status"] == "nothing_found"
    assert kept["generator"].calls == []


async def test_only_what_a_link_left_here_is_found_without_a_message(kept):
    """The index holds what a room made too; its own message is what gives that to the room."""
    made = replace(kept["index"].objs[PNG_SHA], source="generated")
    out = await _create(kept["tools"](media=FakeMediaObjectStore([made])))
    assert out["status"] == "nothing_found"
    assert kept["generator"].calls == []


async def test_references_switched_off_are_off_for_it_too(kept):
    assert (await _create(kept["tools"](refs_allowed=False)))["status"] == "unavailable"
    assert kept["generator"].calls == []


class _Revoking(FakeMediaObjectStore):
    """The index after what was sent here was revoked, while a row of the link still stands."""

    async def lookup(self, *, sha256s):
        return MediaLookup(available=True, revoked=frozenset(sha256s))


async def test_a_picture_revoked_here_does_not_come_back_by_the_link(kept):
    await _append_image(kept["store"], conversation_id="g1", sha256=PNG_SHA)
    revoking = _Revoking(list(kept["index"].objs.values()))
    assert (await _create(kept["tools"](media=revoking)))["status"] == "nothing_found"
    assert kept["generator"].calls == []


async def test_an_index_that_cannot_be_read_is_unavailable_and_not_a_missing_picture(kept):
    out = await _create(kept["tools"](media=FakeMediaObjectStore(fail=True)))
    assert out["status"] == "unavailable" and "couldn't check" in out["note"]
    assert kept["generator"].calls == []
