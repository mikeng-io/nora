"""When recognition works beside arriving items: a second look where the first could not, and a
learning run per unit each day or after enough new items."""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from nora.media.app.face_learning_run import LearningRun
from nora.media.app.face_look import IN_A_ROW
from nora.media.app.face_naming import FaceNaming, Turns
from nora.media.app.room_naming import RoomNaming
from nora.media.domain.recognition import HeldItems, RunLock
from nora.obs.metrics import Metrics

log = logging.getLogger("nora.media.recognition")

TICK_SECONDS = 600.0
RUN_EVERY = timedelta(days=1)
#: New items that bring a run forward, and the least time between two tries.
NEW_ITEMS = 20
LEAST_APART = timedelta(hours=1)
SECOND_LOOKS = 20
#: Looks an item may fail by itself, about an hour of them, before it is given up on.
GIVE_UP_AFTER = 6


class RecognitionLoop:
    def __init__(
        self, *, items: HeldItems, naming: FaceNaming, learning: LearningRun, lock: RunLock,
        last_learned: Callable[[str], Awaitable[datetime | None]], metrics: Metrics,
        turns: Turns, clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rooms: RoomNaming | None = None,
    ) -> None:
        self._rooms = rooms
        self._items = items
        self._naming = naming
        self._learning = learning
        self._lock = lock
        self._last_learned = last_learned
        self._metrics = metrics
        self._turns = turns
        self._clock = clock
        self._sleep = sleep
        self._tried: dict[str, datetime] = {}
        self._completed: dict[str, datetime] = {}
        self._failed: Counter[str] = Counter()
        #: Looks that a passing failure ended: such an item goes behind the others.
        self._held_up: Counter[str] = Counter()

    async def run(self) -> None:
        async with asyncio.TaskGroup() as beside:
            if self._rooms is not None:
                beside.create_task(self._rooms.run())
            beside.create_task(self._run())

    async def _run(self) -> None:
        while True:
            await self._sleep(TICK_SECONDS)
            try:
                await self.tick()
            except Exception as exc:  # noqa: BLE001 - never a traceback that could name a picture
                log.error("recognition: a tick failed: %s", type(exc).__name__)
                self._metrics.inc("nora_errors_total", stage="recognition")

    async def tick(self) -> None:
        async with self._lock() as held:
            if not held:
                return
            units, on = await self._items.units(), await self._items.current_units()
            # Erasing comes first, so that it waits for nothing that cannot be read elsewhere.
            erased = [unit for unit in units if await self._apart(
                self._learning.forget(unit) if unit in on
                else self._learning.forget_withdrawn(unit)) is not False]
            await self._apart(self._look_again())
            for unit in erased:
                if unit in on:
                    await self._apart(self._learn(unit))

    async def _apart(self, work: Awaitable[Any]) -> Any:
        """What `work` gives, or False when it failed, which stops nothing after it."""
        try:
            return await work
        except Exception as exc:  # noqa: BLE001 - never a traceback that could name a picture
            log.error("recognition: a part of a tick failed: %s", type(exc).__name__)
            self._metrics.inc("nora_errors_total", stage="recognition")
            return False

    async def _learn(self, unit: str) -> None:
        if await self._due(unit):
            self._tried[unit] = self._clock()
            if await self._learning.run(unit) == "complete":
                self._completed[unit] = self._clock()

    async def _look_again(self) -> None:
        """Look again at items nobody could look at, while their bytes are held."""
        in_a_row, answered = 0, False
        held_up: list[str] = []
        units = [unit for unit in await self._items.current_units()
                 if await self._apart(self._naming.known(unit))]
        waiting = await self._items.unlooked(units, limit=SECOND_LOOKS, without={
            occasion for occasion, times in self._failed.items() if times >= GIVE_UP_AFTER})
        for item in sorted(waiting, key=lambda item: self._held_up[item.occasion]):
            await self._turns.free()
            named = await self._naming.name(item)
            if named.result == "unavailable":
                in_a_row += 1
                if named.outage:
                    held_up.append(item.occasion)
                else:
                    self._failed[item.occasion] += 1
                if in_a_row >= IN_A_ROW:
                    break
            elif named.result is not None:  # Else nobody looked, which says nothing of either.
                in_a_row, answered = 0, True
                await self._items.record_look(item, named.result)
        self._held_up.update(held_up)
        if answered:  # Others could be looked at, so it was these items and not the service.
            self._failed.update(held_up)

    async def _due(self, unit: str) -> bool:
        now, tried = self._clock(), self._tried.get(unit)
        if tried is not None and now - tried < LEAST_APART:
            return False
        last = self._completed.get(unit) or await self._last_learned(unit)
        return (last is None or now - last >= RUN_EVERY
                or await self._items.new_since(unit, last) >= NEW_ITEMS)
