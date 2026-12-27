"""Her sound on its way to a page that takes it slowly."""

from __future__ import annotations

import asyncio
from typing import Any

from aiohttp import ClientConnectionResetError

from nora.calls.adapters.host import _Page
from nora.calls.app.page_stream import Stop
from nora.calls.domain.her_line import SECOND


class _SlowLine:
    closed = False

    def __init__(self) -> None:
        self.taken: list[Any] = []
        self.free = asyncio.Event()

    async def send_bytes(self, data: bytes) -> None:
        await self.free.wait()
        self.taken.append(data[:1])
        await asyncio.sleep(0)

    async def send_str(self, _data: str) -> None:
        self.taken.append("said")


async def test_sound_keeps_its_order_where_the_page_is_slow() -> None:
    line: Any = _SlowLine()
    page = _Page(line)
    first = asyncio.create_task(page.play(b"a" * 5 * SECOND))
    await asyncio.sleep(0)
    second = asyncio.create_task(page.play(b"b" * SECOND))
    await asyncio.sleep(0)
    line.free.set()
    await asyncio.gather(first, second)
    assert line.taken == [b"a", b"a", b"a", b"b"]


async def test_a_stop_is_said_at_once_and_ends_the_sound_that_still_waits() -> None:
    line: Any = _SlowLine()
    page = _Page(line)
    playing = asyncio.create_task(page.play(b"a" * 5 * SECOND))
    await asyncio.sleep(0)
    await page.say(Stop())
    line.free.set()
    await playing
    await page.play(b"b" * SECOND)
    assert line.taken == ["said", b"a", b"b"]


async def test_what_a_page_that_hung_up_no_longer_takes_is_no_fault() -> None:
    line: Any = _SlowLine()

    async def gone(_data: Any) -> None:
        raise ClientConnectionResetError

    line.send_str = line.send_bytes = gone
    page = _Page(line)
    await page.play(b"a" * SECOND)
    await page.say(Stop())
