"""What a worker of the bridge runtime does when its store or its queue is away: it says so once,
waits and tries again. Only a stop ends it."""

from __future__ import annotations

import asyncio
import logging

log = logging.getLogger("nora.app.bridge_queue")

#: How long a worker waits before it tries again.
RETRY_SECONDS = 2.0


class Outage:
    """Which of a group's workers failed at their last try: one log line when the first fails,
    one when all work again."""

    def __init__(self, group: str) -> None:
        self._group = group
        self._failing: set[object] = set()

    @property
    def lasts(self) -> bool:
        return bool(self._failing)

    def worked(self, worker: object) -> None:
        if worker in self._failing:
            self._failing.discard(worker)
            if not self._failing:
                log.info("%s: works again", self._group)

    async def wait(self, worker: object, error: Exception) -> None:
        """Note the failure and wait. A stop can surface as the failure of what it interrupted,
        such as the return of a claim to a store that is away; it is still a stop."""
        task = asyncio.current_task()
        if task is not None and task.cancelling():
            raise asyncio.CancelledError from error
        if not self._failing:
            # The type alone: a driver's message can name a host or an account.
            log.warning("%s: %s; tried again until it works", self._group, type(error).__name__)
        self._failing.add(worker)
        await asyncio.sleep(RETRY_SECONDS)
