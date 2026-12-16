"""Run deterministic intention verification after condition matching."""

from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import Literal, Protocol

from nora.domain.rollup import HealthRow, adapter_up, polls_healthy
from nora.memory.domain.admission_ports import RoomSlots

ClockEnding = Literal["dropped", "leaked", "unknown"]


@dataclass(frozen=True, slots=True)
class DueIntention:
    unit: str
    id: str
    deadline: datetime
    drops: bool
    origin_room: str | None


class VerificationBatch(Protocol):
    async def due_intention_heads(self, now: datetime) -> Sequence[DueIntention]: ...

    async def window(self, due: DueIntention) -> tuple[datetime, set[tuple[str, str]]]: ...

    async def end(
        self, due: DueIntention, ending: ClockEnding, *, room_busy: Callable[[], bool],
    ) -> None: ...

    async def record_verdicts(self, clock: Callable[[], datetime]) -> None: ...


class VerificationStore(Protocol):
    def batch(self, unit: str | None = None) -> AbstractAsyncContextManager[VerificationBatch]: ...


class HealthReader(Protocol):
    async def health_rows(
        self, *, sources: Sequence[str], start_ms: int, through_ms: int,
        graph_unit: str | None = None, require_preceding: bool | None = None,
    ) -> list[HealthRow]: ...


class IntentionVerifier:
    def __init__(
        self, store: VerificationStore, health: HealthReader, clock: Callable[[], datetime],
        *, max_poll_gap_ms: int, room_slots: RoomSlots,
    ) -> None:
        self._store = store
        self._health = health
        self._clock = clock
        self._max_poll_gap_ms = max_poll_gap_ms
        self._room_slots = room_slots

    async def run_once(self, *, unit: str | None = None) -> None:
        async with self._store.batch(unit) as batch:
            for due in await batch.due_intention_heads(self._clock()):
                if self._room_busy(due):
                    continue
                if due.drops:
                    ending: ClockEnding = "dropped"
                else:
                    opened, sources = await batch.window(due)
                    ending = "leaked" if await self._healthy(due, opened, sources) else "unknown"
                await batch.end(due, ending, room_busy=partial(self._room_busy, due))
            await batch.record_verdicts(self._clock)

    def _room_busy(self, due: DueIntention) -> bool:
        if due.origin_room is None:
            return False
        room = self._room_slots.resolve(due.origin_room, due.unit)
        return room is not None and self._room_slots.held(room)

    async def _healthy(
        self, due: DueIntention, opened: datetime, sources: set[tuple[str, str]],
    ) -> bool:
        if not sources or opened > due.deadline:
            return False
        start, end = (int(at.timestamp() * 1000) for at in (opened, due.deadline))
        rows = await self._health.health_rows(
            sources=sorted({source for source, _ in sources}),
            start_ms=start, through_ms=end, graph_unit=due.unit, require_preceding=True,
        )
        return all(
            _healthy_source(rows, source, scope, start, end, self._max_poll_gap_ms)
            for source, scope in sources
        )


def _healthy_source(
    rows: Sequence[HealthRow], source: str, scope: str, start: int, end: int, gap: int,
) -> bool:
    if not any(row.source == source and row.scope == scope and start <= row.at_ms <= end
               for row in rows):
        return False
    if source == "presence":
        return polls_healthy(
            rows, scope=scope, start_ms=start, end_ms=end,
            max_gap_ms=gap, require_preceding=True,
        )
    return adapter_up(rows, platform=source, start_ms=start, end_ms=end, require_preceding=True)
