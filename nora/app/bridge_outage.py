"""What a worker of the bridge runtime does when its store or its queue is away: it says so once,
waits and tries again. Only a stop ends it."""

from __future__ import annotations

import asyncio
import logging
import traceback

log = logging.getLogger("nora.app.bridge_queue")

#: How long a worker waits before it tries again.
RETRY_SECONDS = 2.0


def _raised_in(error: Exception) -> str:
    """The innermost function of Nora's own that `error` came through."""
    own = [f"{frame.f_globals.get('__name__')}.{frame.f_code.co_name}:{line}"
           for frame, line in traceback.walk_tb(error.__traceback__)
           if str(frame.f_globals.get("__name__")).startswith("nora.")]
    return own[-1] if own else "unknown"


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
            # Not the message: a driver's can name a host or an account.
            log.error("%s: %s in %s; tried again until it works", self._group,
                      type(error).__name__, _raised_in(error))
        self._failing.add(worker)
        await asyncio.sleep(RETRY_SECONDS)
