"""Return False on a failed diagnostic write so callers can count it without interrupting the
poll.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Collection
from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.platform_state import ACCOUNT_LOST
from nora.domain.ports import HealthTransition, SourceHealthEvent
from nora.infra.sql.item_registration import SqlItemRegistration
from nora.infra.sql.schema import SOURCE_HEALTH

log = logging.getLogger("nora.infra.sql.source_health")


class SqlSourceHealthLog:
    """Satisfies `nora.domain.ports.SourceHealthLog`."""

    def __init__(
        self, engine: AsyncEngine, *, clock: Callable[[], float] = time.time,
        registration: SqlItemRegistration | None = None,
    ) -> None:
        self._engine = engine
        self._clock = clock
        self._registration = registration or engine.get_execution_options().get("item_registration")

    async def record(
        self, *, source: str, scope: str, event: SourceHealthEvent, outcome: str,
        at_ms: int, detail: str = "",
    ) -> bool:
        try:
            registration = self._registration
            units = await registration.scope.health_units(source, scope) if registration else None
            async with self._engine.begin() as conn:
                if registration and not units and source == "presence" and outcome != "ok":
                    units = tuple(sorted(registration.scope.units_on().intersection(
                        await self._last_units(conn, source, scope))))
                await self.record_in(
                    conn, source=source, scope=scope, event=event, outcome=outcome,
                    at_ms=at_ms, detail=detail, units=units,
                )
        except Exception as exc:  # noqa: BLE001 — the error's own text carries the row's detail
            log.error("source health row not written (%s %s %s): %s",
                      source, event, outcome, type(exc).__name__)
            return False
        return True

    async def _last_units(
        self, conn: AsyncConnection, source: str, scope: str,
    ) -> tuple[str, ...]:
        """The units of the newest placed reading, for a failed read cannot say its own."""
        h = SOURCE_HEALTH.c
        return tuple(await conn.scalar(sa.select(h.units).where(
            h.source == source, h.scope == scope, sa.func.cardinality(h.units) > 0,
        ).order_by(h.at_ms.desc(), h.id.desc()).limit(1)) or ())

    async def record_in(
        self, conn: AsyncConnection, *, source: str, scope: str, event: SourceHealthEvent,
        outcome: str, at_ms: int, units: Collection[str] | None = None, detail: str = "",
        recorded_at: datetime | None = None,
    ) -> None:
        """Write one reading, whatever the number of units admitted to its source. `units` is
        None only where no membership is known; later placement may then fill it."""
        at = recorded_at or (self._registration.semantic_now() if self._registration else None)
        await conn.execute(sa.insert(SOURCE_HEALTH).values(
            source=source, scope=scope, event=event, outcome=outcome,
            detail=detail, at_ms=at_ms, units=None if units is None else sorted(set(units)),
            recorded_at=at or datetime.fromtimestamp(self._clock(), tz=UTC),
        ))

    async def was_up(self, source: str) -> bool:
        """Whether the record says `source` was ever connected. A loss once proved stays proof,
        for the readings from before it age away. Raises when the record cannot be read."""
        h = SOURCE_HEALTH.c
        told = sa.select(sa.exists().where(
            h.source == source, h.scope == "",
            sa.or_(h.outcome.in_(("up", "stale", "degraded")), h.detail == ACCOUNT_LOST)))
        async with self._engine.connect() as conn:
            return bool(await conn.scalar(told))

    async def transitions(
        self, *, source: str, since_ms: int,
    ) -> tuple[HealthTransition, ...] | None:
        h = SOURCE_HEALTH
        # Old rows encode login state in detail. Extract only the markers and
        # backoff that the poller needs, until the health schema can type them.
        marker = sa.case((h.c.detail == "session", "session"),
                         (h.c.detail == "clean_probe", "clean_probe"))
        backoff = sa.case((h.c.outcome == "backed_off", sa.cast(
            sa.func.substring(h.c.detail, r"(?:^| )([0-9]+)s\Z"), sa.BigInteger,
        )))
        stmt = (
            sa.select(h.c.scope, h.c.outcome, h.c.at_ms, marker.label("marker"),
                      backoff.label("backoff_seconds"))
            .where(h.c.source == source, h.c.event == "transition", h.c.at_ms >= since_ms)
            .order_by(h.c.at_ms, h.c.id)
        )
        try:
            async with self._engine.connect() as conn:
                rows = (await conn.execute(stmt)).all()
        except Exception:
            log.exception("source health transitions not read (%s)", source)
            return None
        return tuple(
            HealthTransition(r.scope, r.outcome, r.at_ms, r.marker, r.backoff_seconds)
            for r in rows
        )
