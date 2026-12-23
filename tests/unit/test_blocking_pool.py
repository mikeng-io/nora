"""Blocking work in threads of its own: it waits its turn, and is refused, never lost or late,
when no thread comes free."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator

import pytest

from nora.infra.blocking import BlockingPool, NoThreadFreeError
from nora.infra.music.ytdlp_source import YtDlpSource


class Held:
    """Work that holds its thread until the test lets it end."""

    def __init__(self) -> None:
        self.began, self.end = threading.Event(), threading.Event()

    def __call__(self) -> str:
        self.began.set()
        self.end.wait()
        return "done"

    def extract_info(self, url: str, *, download: bool) -> None:
        self()


@pytest.fixture
def held() -> Iterator[Held]:
    work = Held()
    yield work
    work.end.set()


async def test_work_without_a_free_thread_is_refused_and_not_run(held: Held) -> None:
    pool = BlockingPool("test", threads=1, longest_wait=0)
    first = asyncio.ensure_future(pool.run(held))
    assert await asyncio.to_thread(held.began.wait, 30)
    ran = []

    with pytest.raises(NoThreadFreeError):
        await pool.run(ran.append, 1)
    held.end.set()

    assert await first == "done"
    await pool.run(ran.append, 2)
    assert ran == [2]
    await pool.aclose()


async def test_a_thread_whose_caller_left_is_free_only_when_its_work_has_ended(
    held: Held,
) -> None:
    pool = BlockingPool("test", threads=1, longest_wait=0)
    left = asyncio.ensure_future(pool.run(held))
    assert await asyncio.to_thread(held.began.wait, 30)
    left.cancel()
    await asyncio.wait([left])

    async with asyncio.timeout(30):  # a guard against a hang, not a bar
        with pytest.raises(NoThreadFreeError):
            await pool.run(held.end.is_set)
    await pool.aclose()


async def test_work_waits_its_turn_for_a_thread(held: Held) -> None:
    pool = BlockingPool("test", threads=1, longest_wait=60)
    first = asyncio.ensure_future(pool.run(held))
    assert await asyncio.to_thread(held.began.wait, 30)
    waiting = asyncio.ensure_future(pool.run(held.end.is_set))
    for _ in range(5):
        await asyncio.sleep(0)
    assert not waiting.done()

    held.end.set()

    assert (await first, await waiting) == ("done", True)
    await pool.aclose()


async def test_a_closed_pool_takes_no_work() -> None:
    pool = BlockingPool("test", threads=1, longest_wait=60)
    await pool.aclose()
    for _ in range(2):
        with pytest.raises(RuntimeError):
            await pool.run(lambda: None)


async def test_a_track_source_without_a_thread_says_so_and_never_that_there_is_nothing(
    held: Held,
) -> None:
    pool = BlockingPool("test", threads=1, longest_wait=0)
    source = YtDlpSource(extractor=held, flat_extractor=held, run=pool.run)
    first = asyncio.ensure_future(source.search(words="generated", limit=1))
    assert await asyncio.to_thread(held.began.wait, 30)

    for asked in (source.search(words="generated", limit=1),
                  source.resolve(query_or_url="generated"),
                  source.related(locator="https://www.youtube.com/watch?v=generated01")):
        with pytest.raises(NoThreadFreeError):
            await asked
    held.end.set()

    assert await first == ()
    await pool.aclose()
