"""Stores that a person looks at the portal, for as long as their browser holds its live
connection, so that Nora, who sends from another process, does not notify them."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from uuid import uuid4

from nora.conversation.domain.notified_devices import OpenPortals

log = logging.getLogger("nora.conversation.open_portals")

#: A connection is said to be open again this often, in seconds, and lapses after `LAPSE_SECONDS`.
RENEW_SECONDS = 10.0
LAPSE_SECONDS = 25.0
#: How often it is asked whether the browser has hung up, in seconds.
LOOK_SECONDS = 1.0


class LookedAt:
    """Keeps one stored row for each connection. A store that fails costs a needless notice at
    most, so it never touches the connection."""

    def __init__(
        self, portals: OpenPortals, *, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._portals = portals
        self._sleep = sleep

    @asynccontextmanager
    async def __call__(self, person_id: str, hung_up: Callable[[], bool]) -> AsyncIterator[None]:
        """Stored while the body runs and `hung_up` says no."""
        task = asyncio.get_running_loop().create_task(self._keep(person_id, hung_up))
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _keep(self, person_id: str, hung_up: Callable[[], bool]) -> None:
        connection = uuid4()
        looks = round(RENEW_SECONDS / LOOK_SECONDS)
        try:
            while not hung_up():
                await self._say(self._portals.opened(connection, person_id, seconds=LAPSE_SECONDS))
                for _ in range(looks):
                    await self._sleep(LOOK_SECONDS)
                    if hung_up():
                        return
        finally:
            await self._say(self._portals.closed(connection))

    async def _say(self, write: Awaitable[None]) -> None:
        try:
            await write
        except Exception as exc:  # noqa: BLE001 — names no person
            log.warning("open portal not stored: error=%s", type(exc).__name__)
