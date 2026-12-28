"""Run Observe's clock, matcher and verifier without an agent occasion."""

import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from time import monotonic
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncEngine

from nora.app.loop_nudges import LoopNudges
from nora.app.tick_grid import aligned_ticks
from nora.config import AnalyticsConfig
from nora.domain.ports import PageFetcher
from nora.domain.ticks import TICK_SECONDS
from nora.domain.work_nudges import WorkKind
from nora.infra.sql.item_registration import units_on
from nora.infra.sql.revisions import SqlRevisionStore
from nora.infra.sql.work_nudges import nudges_of
from nora.memory import DeliveryAudiences, RoomSlots

log = logging.getLogger(__name__)


class _Executor(Protocol):
    async def run_once(self, *, unit: str | None = None) -> None: ...


class _Clock(_Executor, Protocol):
    async def left(self, unit: str) -> datetime | None: ...


class _PutBack(Protocol):
    async def settle(self, unit: str, since: datetime) -> None: ...


class GraphObserve:
    def __init__(
        self, *, clock: _Clock, matcher: _Executor, verifier: _Executor,
        watches: _Executor | None, metrics: Any,
        mono: Callable[[], float] = monotonic,
        startup_grace_seconds: float = 2.0 * TICK_SECONDS, nudges: LoopNudges | None = None,
        units: Callable[[], frozenset[str] | None] = lambda: None,
        since: Callable[[], Awaitable[Mapping[str, datetime]]] | None = None,
        put_back: _PutBack | None = None,
    ) -> None:
        self._units, self._since, self._put_back = units, since, put_back
        #: The units on whose past while they were off is settled.
        self._settled: set[str] = set()
        self._pause = (nudges or LoopNudges()).pause(WorkKind.DUE_TIME)
        self._clock = clock
        self._executors = (("graph_clock", clock), ("condition_matcher", matcher),
                           ("intention_verify", verifier), ("watch_poller", watches))
        self._metrics = metrics
        self._mono = mono
        self._startup_grace = max(0.0, startup_grace_seconds)
        self._started_at: float | None = None
        self._last_tick: float | None = None

    def _tick_age(self) -> float:
        if self._last_tick is not None:
            return max(0.0, self._mono() - self._last_tick)
        if self._started_at is None:
            return 0.0
        return max(0.0, self._mono() - self._started_at - self._startup_grace)

    async def tick(self, unit: str | None = None) -> bool:
        """One Observe pass over the units that are on, limited to `unit` when one is given. False
        when a stage failed."""
        whole = await self.settle_back()
        on = self._units()
        looks = [unit] if on is None else sorted(
            self._settled if unit is None else self._settled & {unit})
        for one in looks:
            whole = await self._look(one) and whole
        self._last_tick = self._mono()
        return whole

    async def settle_back(self) -> bool:
        """End what came due in a unit while it was off, before anything looks at it. False when
        that failed: until it is done, the unit waits."""
        on = self._units()
        if on is None:
            return True
        self._settled &= on
        if not (back := on - self._settled):
            return True
        try:
            since = await self._since() if self._since is not None else {}
            for unit in sorted(back):
                if self._put_back is not None and (at := since.get(unit)) is not None:
                    await self._put_back.settle(unit, at)
                self._settled.add(unit)
        except Exception:
            log.exception("what came due while a unit was off is not settled")
            self._metrics.inc("nora_errors_total", stage="put_back")
            return False
        return True

    async def _look(self, unit: str | None) -> bool:
        whole = True
        for stage, executor in self._executors:
            if executor is None:
                continue
            try:
                await executor.run_once(unit=unit)
                self._metrics.inc("nora_graph_observe_ticks_total", stage=stage, outcome="ok")
            except Exception:
                whole = False
                log.exception("observe tick failed (%s)", stage)
                self._metrics.inc("nora_graph_observe_ticks_total", stage=stage, outcome="error")
                self._metrics.inc("nora_errors_total", stage=stage)
            self._last_tick = self._mono()
        return whole

    async def left(self, unit: str) -> datetime | None:
        """When the unit's next schedule falls due; None when it has none."""
        return await self._clock.left(unit)

    async def run(self) -> None:
        self._started_at = self._mono()
        if hasattr(self._metrics, "gauge_function"):
            self._metrics.gauge_function("nora_graph_observe_last_tick_age_seconds", self._tick_age)
        async for _ in aligned_ticks(TICK_SECONDS, immediate=True, sleep=self._pause.sleep):
            await self.tick()


def graph_observe(
    engine: AsyncEngine, clock: Callable[[], datetime], metrics: Any,
    provider: PageFetcher | None = None, *, room_slots: RoomSlots,
    analytics: AnalyticsConfig | None = None,
    operational_clock: Callable[[], datetime] | None = None,
    graph_reads: tuple[Any, Any] | None = None,
    delivery_rooms: DeliveryAudiences | None = None,
) -> GraphObserve:
    import nora.memory as memory

    analytics = analytics if analytics is not None else AnalyticsConfig()
    revisions = SqlRevisionStore(engine)
    return GraphObserve(
        clock=memory.wire.graph_clock(engine, clock),
        matcher=memory.wire.condition_matcher(
            engine,
            # The identity access and lineage policy every pass's audience read is built from.
            memory.wire.graph_query_engine(engine, *graph_reads) if graph_reads else None,
            delivery_rooms,
        ),
        verifier=memory.wire.intention_verifier(
            engine, clock, max_poll_gap_seconds=analytics.health_max_poll_gap_seconds,
            room_slots=room_slots,
        ),
        watches=(memory.wire.watch_poller(engine, operational_clock or clock, provider)
                 if provider is not None else None),
        metrics=metrics, nudges=nudges_of(engine),
        units=lambda: units_on(engine), since=lambda: revisions.units_since(),
        put_back=memory.wire.put_back(engine, clock),
    )
