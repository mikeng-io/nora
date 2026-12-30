"""Measure durable bridge work and action state in Postgres. Unavailable readings keep aggregate
fields at None; nothing_found requires a complete empty read."""

from __future__ import annotations

import datetime as _dt
import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

import sqlalchemy as sa

from .telemetry import (
    ACTION_OPS,
    ACTION_OUTCOMES,
    INSPECTION_RESULTS,
    LIFECYCLE_EVENTS,
    WORK_OUTCOMES,
    InspectionResult,
)

log = logging.getLogger("nora.platform.bridge.inspection")

_BACKLOG_GAUGES = (
    "nora_bridge_deferred_work_entries",
    "nora_bridge_retained_work_entries",
    "nora_bridge_retained_actions",
)

#: `bridge_work` states that mean unfinished obligations (deferred depth) vs
#: terminal-but-retained evidence (failure retention). Terminal states
#: (`done`, `intentional_skip`, `cancelled`) are neither.
_DEFERRED_STATES = frozenset({"pending", "running", "retryable_failure"})
_RETAINED_STATES = frozenset({"failed_retained", "uncertain"})


@dataclass(frozen=True)
class DbSnapshot:
    """The `bridge_work`/`bridge_action` reading. `error` set ⇒ `None`s."""
    deferred: dict[str, int] | None = None
    retained: dict[str, int] | None = None
    uncertain_actions: int | None = None
    oldest_due_seconds: float | None = None
    error: str | None = None


@dataclass(frozen=True)
class QueueInspection:
    """Unavailable snapshots keep aggregate fields at None. `nothing_found` requires a complete
    empty read."""
    status: InspectionResult
    platform: str
    deferred: dict[str, int] = field(default_factory=dict)
    retained: dict[str, int] = field(default_factory=dict)
    uncertain_actions: int | None = None
    oldest_due_seconds: float | None = None
    db_status: str = "skipped"          # ok | skipped | unavailable
    detail: str = ""


class QueueInspector:
    """Read durable `bridge_work` and `bridge_action` backlog per platform."""

    def __init__(self, *, engine: Any = None, metrics: Any = None) -> None:
        self._engine = engine
        self._metrics = metrics

    async def inspect(self, platform: str) -> QueueInspection:
        """Read the DB section for `platform`, publish gauges, and count the inspection."""
        db = await self._db_depth(platform)
        if db.error:
            status: InspectionResult = "unavailable"
        elif not db.deferred and not db.retained and not db.uncertain_actions:
            status = "nothing_found"
        else:
            status = "ok"

        detail = f"db: {db.error}" if db.error else ""
        inspection = QueueInspection(
            status=status,
            platform=platform,
            deferred=db.deferred or {},
            retained=db.retained or {},
            uncertain_actions=db.uncertain_actions,
            oldest_due_seconds=db.oldest_due_seconds,
            db_status=("unavailable" if db.error
                       else "ok" if self._engine is not None else "skipped"),
            detail=detail,
        )
        self._publish(inspection)
        return inspection

    # ---- Postgres section ---------------------------------------------------

    async def _db_depth(self, platform: str) -> DbSnapshot:
        if self._engine is None:
            return DbSnapshot()
        try:
            async with self._engine.connect() as conn:
                rows = (await conn.execute(sa.text(
                    "SELECT state, count(*) AS n FROM bridge_work"
                    " WHERE platform = :p GROUP BY state"),
                    {"p": platform})).all()
                by_state = {r[0]: int(r[1]) for r in rows}
                oldest = (await conn.execute(sa.text(
                    "SELECT min(due_at) FROM bridge_work"
                    " WHERE platform = :p"
                    " AND state IN ('pending','running','retryable_failure')"),
                    {"p": platform})).scalar_one_or_none()
                uncertain_actions = int((await conn.execute(sa.text(
                    "SELECT count(*) FROM bridge_action"
                    " WHERE platform = :p AND state = 'uncertain'"),
                    {"p": platform})).scalar_one())
            deferred = {s: n for s, n in by_state.items()
                        if s in _DEFERRED_STATES}
            retained = {s: n for s, n in by_state.items()
                        if s in _RETAINED_STATES}
            oldest_due = None
            if oldest is not None:
                due = (oldest.replace(tzinfo=_dt.UTC)
                       if oldest.tzinfo is None else oldest)
                oldest_due = max(
                    0.0, (_dt.datetime.now(_dt.UTC) - due).total_seconds())
            return DbSnapshot(deferred=deferred, retained=retained,
                              uncertain_actions=uncertain_actions,
                              oldest_due_seconds=oldest_due)
        except Exception as exc:  # noqa: BLE001 — telemetry is never load-bearing; type name logged, message withheld
            log.debug("bridge db depth read failed (%s)",
                      type(exc).__name__)
            return DbSnapshot(error=type(exc).__name__)

    # ---- publication ---------------------------------------------------------

    def forget(self, platform: str) -> None:
        """Drop the platform's backlog: a value no longer measured would pass for the present."""
        if self._metrics is not None:
            for name in _BACKLOG_GAUGES:
                self._metrics.forget_gauge(name, platform=platform)

    def _publish(self, inspection: QueueInspection) -> None:
        """Publish only complete aggregates because missing measurements cannot stand for zero."""
        if self._metrics is None:
            return
        m, platform = self._metrics, inspection.platform
        self.forget(platform)
        if inspection.status != "unavailable":
            if inspection.db_status == "ok":
                for state in sorted(_DEFERRED_STATES):
                    m.gauge("nora_bridge_deferred_work_entries",
                            inspection.deferred.get(state, 0),
                            platform=platform, state=state)
                for state in sorted(_RETAINED_STATES):
                    m.gauge("nora_bridge_retained_work_entries",
                            inspection.retained.get(state, 0),
                            platform=platform, state=state)
            if inspection.uncertain_actions is not None:
                m.gauge("nora_bridge_retained_actions",
                        inspection.uncertain_actions,
                        platform=platform, state="uncertain")
        m.inc("nora_bridge_inspections_total",
              platform=platform, result=inspection.status)


def prime(metrics: Any, platforms: Sequence[str], *,
          work_kinds: Iterable[str], action_ops: Iterable[str] = ACTION_OPS
          ) -> None:
    """Prime counters at zero because increase misses the first event if the first sample is one.
    Pass the real label tuples: a placeholder primes a series nothing increments. Disabled
    platforms stay absent."""
    if metrics is None:
        return
    for platform in platforms:
        for result in INSPECTION_RESULTS:
            metrics.inc("nora_bridge_inspections_total", 0,
                        platform=platform, result=result)
        for event in LIFECYCLE_EVENTS:
            metrics.inc("nora_bridge_queue_events_total", 0,
                        platform=platform, event=event)
        for kind in work_kinds:
            for outcome in WORK_OUTCOMES:
                metrics.inc("nora_bridge_work_attempts_total", 0,
                            platform=platform, kind=kind, outcome=outcome)
        for op in action_ops:
            for outcome in ACTION_OUTCOMES:
                metrics.inc("nora_bridge_actions_total", 0,
                            platform=platform, op=op, outcome=outcome)
