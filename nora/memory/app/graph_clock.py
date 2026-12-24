"""Place current graph schedules on the logical UTC tick grid."""

from collections.abc import Callable
from datetime import datetime
from typing import Protocol

from nora.domain.ticks import tick_of_at


class DueSchedules(Protocol):
    async def publish_due(self, tick: int, *, unit: str | None = None) -> None: ...

    async def next_publication(self, unit: str) -> datetime | None: ...


class GraphClock:
    def __init__(self, store: DueSchedules, clock: Callable[[], datetime]) -> None:
        self._store = store
        self._clock = clock

    async def run_once(self, *, unit: str | None = None) -> None:
        """Publish what is due by now; `unit` limits it to one unit's schedules."""
        await self._store.publish_due(tick_of_at(self._clock()), unit=unit)

    async def left(self, unit: str) -> datetime | None:
        """When the unit's next schedule falls due; None when it has none."""
        return await self._store.next_publication(unit)
