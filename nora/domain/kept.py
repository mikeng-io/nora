"""What is kept in a store before an act begins, and is taken back where the act then does not."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TypeVar

log = logging.getLogger("nora.domain.kept")
T = TypeVar("T")


async def kept(work: Awaitable[T], take_back: Callable[[T], Awaitable[None]]) -> T:
    """The result of `work`, which also runs to its end when the caller is cancelled meanwhile:
    then `take_back` gets it, since only here is it known that nothing was begun after it. A second
    cancel stops both, and what is kept by then stays in doubt."""
    doing = asyncio.ensure_future(work)
    try:
        return await asyncio.shield(doing)
    except asyncio.CancelledError:
        try:
            await take_back(await doing)
        except Exception as error:  # noqa: BLE001 — what stays is in doubt, as after a crash
            log.warning("what was kept could not be taken back (%s)", type(error).__name__)
        raise
