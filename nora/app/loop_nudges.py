"""The home version of the work nudge: it ends the wait of the loop in this process that owns the
kind, now or when the work falls due. Work recorded by another process waits for that loop's own
interval."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from weakref import WeakSet

from nora.domain.work_nudges import WorkKind, WorkNudges


class NudgedPause:
    """One loop's pause between looks. A nudge that arrives during a look ends the next pause."""

    def __init__(self) -> None:
        self._nudged = asyncio.Event()

    def end(self) -> None:
        self._nudged.set()

    async def sleep(self, seconds: float) -> None:
        with suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                await self._nudged.wait()
        self._nudged.clear()


class LoopNudges:
    """Satisfies `nora.domain.work_nudges.WorkNudges` for the loops of one process. Where none of
    them runs, `queue` takes every nudge in their place."""

    def __init__(
        self, clock: Callable[[], datetime] = lambda: datetime.now(UTC), *,
        queue: WorkNudges | None = None,
    ) -> None:
        self._clock, self._queue = clock, queue
        self._pauses: dict[WorkKind, WeakSet[NudgedPause]] = {kind: WeakSet() for kind in WorkKind}
        # One waiting time for each kind and key: the earliest asked for.
        self._later: dict[tuple[WorkKind, str], tuple[datetime, asyncio.TimerHandle]] = {}

    def pause(self, kind: WorkKind) -> NudgedPause:
        """A pause for one loop that owns `kind`, for as long as that loop keeps it."""
        pause = NudgedPause()
        self._pauses[kind].add(pause)
        return pause

    def send(self, kind: WorkKind, key: str, at: datetime | None = None) -> None:
        if self._queue is not None:
            self._queue.send(kind, key, at)
            return
        if not self._pauses[kind]:
            return
        delay = 0.0 if at is None else (at - self._clock()).total_seconds()
        waiting = self._later.get((kind, key))
        if at is not None and delay > 0:
            if waiting is not None and waiting[0] <= at:
                return
            timer = asyncio.get_running_loop().call_later(delay, self._fall_due, kind, key)
            self._later[kind, key] = at, timer
        else:
            self._later.pop((kind, key), None)
            self._end(kind)
        if waiting is not None:
            waiting[1].cancel()

    def _fall_due(self, kind: WorkKind, key: str) -> None:
        self._later.pop((kind, key), None)
        self._end(kind)

    def _end(self, kind: WorkKind) -> None:
        for pause in self._pauses[kind]:
            pause.end()
