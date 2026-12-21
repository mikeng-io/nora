"""Run deterministic intention verification after condition matching."""

from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import Literal, Protocol

from nora.domain.rollup import HealthRow
from nora.domain.source_coverage import CoverageReference, judge
from nora.memory.domain.admission_ports import RoomSlots

ClockEnding = Literal["dropped", "leaked", "unknown"]


@dataclass(frozen=True, slots=True)
class DueIntention:
    unit: str
    id: str
    deadline: datetime
    drops: bool
    origin_room: str | None


Cover = Callable[[DueIntention], Awaitable[CoverageReference]]


class VerificationBatch(Protocol):
    async def due_intention_heads(self, now: datetime) -> Sequence[DueIntention]: ...

    async def window(self, due: DueIntention) -> tuple[datetime, set[tuple[str, str]]]: ...

    async def end(
        self, due: DueIntention, ending: ClockEnding, *, room_busy: Callable[[], bool],
    ) -> None: ...

    async def record_verdicts(self, clock: Callable[[], datetime], cover: Cover) -> None: ...

    async def request_reconsideration(self, clock: Callable[[], datetime]) -> None: ...


class VerificationStore(Protocol):
    def batch(self, unit: str | None = None) -> AbstractAsyncContextManager[VerificationBatch]: ...


class HealthReader(Protocol):
    async def coverage_rows(
        self, reference: CoverageReference, *, unit: str,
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
                ending: ClockEnding = "dropped"
                if not due.drops:
                    coverage = await self._coverage(batch, due)
                    ending = "leaked" if coverage.state == "covered" else "unknown"
                await batch.end(due, ending, room_busy=partial(self._room_busy, due))
            await batch.record_verdicts(self._clock, partial(self._coverage, batch))
            await batch.request_reconsideration(self._clock)

    def _room_busy(self, due: DueIntention) -> bool:
        if due.origin_room is None:
            return False
        room = self._room_slots.resolve(due.origin_room, due.unit)
        return room is not None and self._room_slots.held(room)

    async def _coverage(self, batch: VerificationBatch, due: DueIntention) -> CoverageReference:
        opened, sources = await batch.window(due)
        start, end = (int(at.timestamp() * 1000) for at in (opened, due.deadline))
        # The deadline is the watermark: what was learned later cannot settle the window.
        reference = CoverageReference(
            "deadline", tuple(sorted(sources)) if opened <= due.deadline else (), start, end,
            observed_ms=end, recorded_ms=end, max_gap_ms=self._max_poll_gap_ms,
        )
        return judge(reference, await self._health.coverage_rows(reference, unit=due.unit))
