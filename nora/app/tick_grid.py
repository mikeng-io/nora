"""Runtime scheduling on the UTC grid."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable

from nora.domain.ticks import seconds_to_boundary


async def aligned_ticks(
    interval: float, *, immediate: bool = False,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> AsyncIterator[None]:
    if immediate:
        yield
    while True:
        await sleep(seconds_to_boundary(interval))
        yield
