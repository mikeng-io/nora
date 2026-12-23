"""Measure waiting and pending separately because stream length includes retained history. Pending
age starts at delivery. Recheck the cursor after scanning and retry once if it moved. Incomplete or
incoherent samples cannot publish an exact backlog. Deferred counts durable work rows still owning
obligations, since an empty stream is not finished work."""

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

CONSUMER_GROUP = "nora-v1"
_BACKLOG_GAUGES = (
    "nora_bridge_queue_waiting_entries", "nora_bridge_queue_waiting_oldest_seconds",
    "nora_bridge_queue_pending_entries", "nora_bridge_queue_pending_oldest_seconds",
    "nora_bridge_deferred_work_entries", "nora_bridge_retained_work_entries",
    "nora_bridge_retained_actions",
)
_STREAM_PREFIX = "nq:in:"

#: `bridge_work` states that mean unfinished obligations (deferred depth) vs
#: terminal-but-retained evidence (failure retention). Terminal states
#: (`done`, `intentional_skip`, `cancelled`) are neither.
_DEFERRED_STATES = frozenset({"pending", "running", "retryable_failure"})
_RETAINED_STATES = frozenset({"failed_retained", "uncertain"})


def _entry_ms(stream_id: str) -> int:
    """The enqueue-time millis a Redis stream id carries (`<ms>-<seq>`)."""
    return int(str(stream_id).split("-", 1)[0])


@dataclass(frozen=True)
class StreamSnapshot:
    """One stream's queue reading. `error` set ⇒ the numeric fields are
    `None`, not zero."""
    stream: str
    waiting: int | None = None
    waiting_oldest_ms: int | None = None
    pending: int | None = None
    pending_oldest_ms: int | None = None
    coherent: bool = True
    truncated: bool = False
    error: str | None = None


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
    """Unavailable snapshots keep aggregate fields at None. Partial marks surviving observations,
    while nothing_found requires a complete empty read."""
    status: InspectionResult
    platform: str
    waiting_entries: int | None = None
    waiting_oldest_ms: int | None = None
    pending_entries: int | None = None
    pending_oldest_ms: int | None = None
    deferred: dict[str, int] = field(default_factory=dict)
    retained: dict[str, int] = field(default_factory=dict)
    uncertain_actions: int | None = None
    oldest_due_seconds: float | None = None
    partial: bool = False               # degraded, but ≥1 section measured
    coherent: bool = True
    truncated: bool = False             # a bounded scan hit its cap
    db_status: str = "skipped"          # ok | skipped | unavailable
    detail: str = ""
    streams: tuple[StreamSnapshot, ...] = ()


class QueueInspector:
    """Check coherence across bounded pages of stream and durable work and action state."""

    def __init__(self, redis: Any, *, engine: Any = None,
                 metrics: Any = None, group: str = CONSUMER_GROUP,
                 page_size: int = 500, max_pages: int = 10) -> None:
        self._redis = redis
        self._engine = engine
        self._metrics = metrics
        self._group = group
        self._page = page_size
        self._max_pages = max_pages

    async def inspect(self, streams: Sequence[str], *, platform: str = ""
                      ) -> QueueInspection:
        """Read every named stream plus the DB section; publish what was
        actually measured and count the inspection itself."""
        snaps: list[StreamSnapshot] = []
        for stream in streams:
            snaps.append(await self._inspect_stream(stream))
        db = await self._db_depth(platform)

        stream_errors = [s for s in snaps if s.error]
        incoherent = any(not s.coherent for s in snaps)
        truncated = any(s.truncated for s in snaps)
        degraded = bool(stream_errors) or incoherent or truncated \
            or bool(db.error)
        # Retain measured sections so partial distinguishes degraded readings from total failure.
        partial = degraded and (
            any(not s.error for s in snaps)
            or (self._engine is not None and not db.error))

        if degraded:
            status: InspectionResult = "unavailable"
            waiting = pending = waiting_oldest = pending_oldest = None
        else:
            waiting = sum(s.waiting or 0 for s in snaps)
            pending = sum(s.pending or 0 for s in snaps)
            ages_w = [s.waiting_oldest_ms for s in snaps
                      if s.waiting_oldest_ms is not None]
            ages_p = [s.pending_oldest_ms for s in snaps
                      if s.pending_oldest_ms is not None]
            waiting_oldest = max(ages_w) if ages_w else None
            pending_oldest = max(ages_p) if ages_p else None
            # every durable obligation/failure counts toward "something
            # found" — a lone uncertain action is not nothing
            if (waiting == 0 and pending == 0 and not db.deferred
                    and not db.retained and not db.uncertain_actions):
                status = "nothing_found"
            else:
                status = "ok"

        detail = "; ".join(filter(None, [
            *(f"{s.stream}: {s.error}" for s in stream_errors),
            "db: " + db.error if db.error else "",
            "scan did not converge" if incoherent else "",
            "a bounded scan hit its cap" if truncated else "",
        ]))
        inspection = QueueInspection(
            status=status, platform=platform,
            waiting_entries=waiting, waiting_oldest_ms=waiting_oldest,
            pending_entries=pending, pending_oldest_ms=pending_oldest,
            deferred=db.deferred or {}, retained=db.retained or {},
            uncertain_actions=db.uncertain_actions,
            oldest_due_seconds=db.oldest_due_seconds,
            partial=partial, coherent=not incoherent, truncated=truncated,
            db_status=("unavailable" if db.error
                       else "ok" if self._engine is not None else "skipped"),
            detail=detail, streams=tuple(snaps))
        self._publish(inspection)
        return inspection

    # ---- Redis section ----------------------------------------------------

    async def _inspect_stream(self, stream: str) -> StreamSnapshot:
        try:
            return await self._read_stream(stream)
        except Exception as exc:  # noqa: BLE001 — telemetry is never load-bearing; type name logged, message withheld
            # One stream's failure must not become another's data — the
            # aggregate reports unavailable, fields stay None. The TYPE name
            # only: an exception's message/stack can carry internals.
            log.debug("queue inspection of %s failed (%s)",
                      stream, type(exc).__name__)
            return StreamSnapshot(stream=stream, error=type(exc).__name__)

    async def _read_stream(self, stream: str) -> StreamSnapshot:
        now_ms = await self._now_ms()
        # Without a group the delivery cursor is 0-0, so every existing entry is waiting.
        last_delivered = await self._last_delivered(stream) or "0-0"

        waiting, oldest_waiting, wait_capped = await self._waiting(
            stream, last_delivered, now_ms)
        pending, oldest_pending, pend_capped = await self._pending(stream)
        coherent = await self._last_delivered(stream) == last_delivered
        if not coherent:
            # The group moved mid-scan: retry once for a coherent sample,
            # then report honestly rather than publish a torn read.
            last2 = await self._last_delivered(stream)
            waiting, oldest_waiting, wait_capped = await self._waiting(
                stream, last2 or "0-0", now_ms)
            pending, oldest_pending, pend_capped = await self._pending(
                stream)
            coherent = await self._last_delivered(stream) == last2
        return StreamSnapshot(
            stream=stream, waiting=waiting,
            waiting_oldest_ms=oldest_waiting, pending=pending,
            pending_oldest_ms=oldest_pending, coherent=coherent,
            truncated=wait_capped or pend_capped)

    async def _now_ms(self) -> int:
        secs, micros = await self._redis.time()
        return secs * 1000 + micros // 1000

    async def _last_delivered(self, stream: str) -> str | None:
        try:
            groups = await self._redis.xinfo_groups(stream)
        except Exception as exc:
            # NOGROUP: group not created yet; "no such key": the stream itself
            # is absent. Both are a checked-empty answer — "0-0".
            if "NOGROUP" in str(exc) or "no such key" in str(exc):
                return None
            raise
        for g in groups:
            name = g.get("name")
            if (name == self._group
                    or (isinstance(name, bytes)
                        and name.decode() == self._group)):
                lid = g.get("last-delivered-id") or g.get("last_delivered_id")
                return (lid.decode() if isinstance(lid, bytes) else lid) or "0-0"
        return None

    async def _waiting(self, stream: str, last_delivered: str,
                       now_ms: int) -> tuple[int, int | None, bool]:
        """Page strictly beyond the last delivered ID to exclude delivered history."""
        total = 0
        oldest_ms: int | None = None
        cursor = f"({last_delivered}"
        truncated = False
        for _ in range(self._max_pages):
            entries = await self._redis.xrange(
                stream, min=cursor, max="+", count=self._page)
            if not entries:
                break
            for entry_id, _fields in entries:
                eid = entry_id.decode() if isinstance(entry_id, bytes) \
                    else entry_id
                total += 1
                if oldest_ms is None:
                    oldest_ms = now_ms - _entry_ms(eid)
                cursor = f"({eid}"
            if len(entries) < self._page:
                break
        else:
            truncated = True
        return total, oldest_ms, truncated

    async def _pending(self, stream: str
                       ) -> tuple[int, int | None, bool]:
        """Use server idle time since delivery and mark capped age scans incomplete."""
        try:
            summary = await self._redis.xpending(stream, self._group)
        except Exception as exc:
            if "NOGROUP" in str(exc) or "no such key" in str(exc):
                return 0, None, False   # no group ⇒ no PEL — checked empty
            raise
        count = (int(summary.get("pending", 0))
                 if isinstance(summary, dict) else int(summary[0]))
        if count == 0:
            return 0, None, False
        entries = await self._redis.xpending_range(
            stream, self._group, min="-", max="+", count=self._page)
        idles = [int(e["time_since_delivered"]) for e in entries
                 if e.get("time_since_delivered") is not None]
        # `len(entries) < count` ⇒ entries beyond the page went unscanned —
        # the age seen is a lower bound on the true max idle, not the max.
        return count, (max(idles) if idles else None), len(entries) < count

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
        # A scan that hit its cap found more than it can count: the last whole reading stands, or
        # the alerts on a backlog would end where it is largest.
        if not inspection.truncated or inspection.db_status == "unavailable":
            self.forget(platform)
        if inspection.status != "unavailable":
            if inspection.waiting_entries is not None:
                m.gauge("nora_bridge_queue_waiting_entries",
                        inspection.waiting_entries, platform=platform)
            if (inspection.waiting_oldest_ms is not None
                    or inspection.waiting_entries == 0):
                m.gauge("nora_bridge_queue_waiting_oldest_seconds",
                        (inspection.waiting_oldest_ms or 0) / 1000,
                        platform=platform)
            if inspection.pending_entries is not None:
                m.gauge("nora_bridge_queue_pending_entries",
                        inspection.pending_entries, platform=platform)
            if (inspection.pending_oldest_ms is not None
                    or inspection.pending_entries == 0):
                m.gauge("nora_bridge_queue_pending_oldest_seconds",
                        (inspection.pending_oldest_ms or 0) / 1000,
                        platform=platform)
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
