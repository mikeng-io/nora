"""The public door's look at a picture: one at a time, over when the recogniser is done with it,
never tried again, and with no picture read before its turn."""

from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest

from nora.domain.faces import FaceResult
from nora.media.app.one_look import MOST_BYTES, OneLook
from nora.media.domain.gallery import MediumKey, PostMedium
from nora.testing import FakeBlobStore, FakeFaceFinder

PICTURE = b"\xff\xd8\xff a generated picture"


def _medium(data: bytes = PICTURE) -> PostMedium:
    return PostMedium(
        key=MediumKey(uuid4(), 1), unit="friends", graph_id="post", network="generated",
        poster="ada", shared_at=datetime.now(UTC), sha256=hashlib.sha256(data).hexdigest(),
        media_type="image/jpeg", size=len(data), in_post=1, small=None, width=None, height=None,
        seconds=None)


class _Held(FakeFaceFinder):
    """Works on each picture until it is let go."""

    def __init__(self, answer: FaceResult | None = None) -> None:
        super().__init__()
        self.at_work = 0
        self.most = 0
        self.began, self.let_go = asyncio.Event(), asyncio.Event()
        self._answer = answer

    async def find_faces(self, data: bytes) -> FaceResult:
        self.at_work += 1
        self.most = max(self.most, self.at_work)
        self.began.set()
        await self.let_go.wait()
        self.at_work -= 1
        return self._answer or await super().find_faces(data)


@pytest.fixture
async def blobs() -> FakeBlobStore:
    store = FakeBlobStore()
    await store.put(data=PICTURE)
    return store


async def test_one_picture_at_a_time_and_none_read_before_its_turn(blobs: Any) -> None:
    finder, read, opened = _Held(), 0, blobs.open

    async def _open(*, key: str) -> Any:
        nonlocal read
        read += 1
        return await opened(key=key)

    blobs.open = _open
    look = OneLook(finder=finder, blobs=blobs, wait_seconds=30)
    looks = [asyncio.create_task(look.at(_medium())) for _ in range(5)]
    await finder.began.wait()
    assert read == 1
    finder.let_go.set()
    assert all(found is not None for found in await asyncio.gather(*looks))
    assert look._looking is None, "what was found is not kept"
    assert (finder.most, len(finder.calls)) == (1, 5)


async def test_the_turn_is_not_over_because_whoever_asked_left(blobs: Any) -> None:
    finder = _Held()
    look = OneLook(finder=finder, blobs=blobs, wait_seconds=0.02)
    left = asyncio.create_task(look.at(_medium()))
    await finder.began.wait()
    left.cancel()
    with pytest.raises(asyncio.CancelledError):
        await left
    async with asyncio.timeout(20):  # Another turn would begin a look that never ends.
        assert await look.at(_medium()) is None
    assert finder.at_work == finder.most == 1, "it is still at that picture"
    finder.let_go.set()
    patient = OneLook(finder=finder, blobs=blobs)
    assert await patient.at(_medium()) is not None


async def test_after_a_picture_it_ran_out_of_time_on_no_other_is_sent_for_a_while(
    blobs: Any,
) -> None:
    finder = _Held(FaceResult("unavailable", reason="timeout"))
    finder.let_go.set()
    look = OneLook(finder=finder, blobs=blobs, wait_seconds=0.02, rest_seconds=3600)
    assert await look.at(_medium()) is None
    finder.began.clear()
    assert await look.at(_medium()) is None
    assert not finder.began.is_set()


async def test_a_failure_ends_the_turn_and_is_not_tried_again(blobs: Any) -> None:
    finder = FakeFaceFinder()
    look = OneLook(finder=finder, blobs=blobs, wait_seconds=0.02)
    finder.down = True
    assert await look.at(_medium()) is None
    assert len(finder.calls) == 1
    blobs.blobs.clear()
    assert await look.at(_medium()) is None
    finder.down = False
    await blobs.put(data=PICTURE)
    assert await look.at(_medium()) is not None


async def test_a_picture_larger_than_the_recogniser_takes_is_never_held() -> None:
    read: list[int] = []

    class _Large:
        size = MOST_BYTES + 1

        async def pieces(self, start: int, stop: int) -> Any:
            read.append(stop)
            yield PICTURE

    class _Blobs:
        async def open(self, *, key: str) -> Any:
            return _Large()

    assert await OneLook(finder=FakeFaceFinder(), blobs=_Blobs()).at(_medium()) is None
    assert read == []
