"""`SourceHealthLog` over SQLAlchemy Core: the append-only `source_health`
table.

`record` never raises: it runs beside a presence poll or an adapter health
sample, and a health row that cannot be written must never stop the work it
describes. A failure is logged and answered False; the caller counts it.

`metrics` is injected, never imported (`nora.infra` sits below `nora.obs`,
`SqlRecordStore.__init__` has the argument).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.ports import HealthTransition, SourceHealthEvent
from nora.infra.sql.item_registration import SqlItemRegistration, epoch_ms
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
            units = await registration.scope.health_units(source, scope) if registration else ()
            async with self._engine.begin() as conn:
                for unit in units or (None,):
                    await self.record_in(
                        conn, source=source, scope=scope, event=event, outcome=outcome,
                        at_ms=at_ms, detail=detail, unit=unit,
                    )
        except Exception:
            log.exception("source health row not written (%s %s %s)", source, event, outcome)
            return False
        return True

    async def record_in(
        self, conn: AsyncConnection, *, source: str, scope: str, event: SourceHealthEvent,
        outcome: str, at_ms: int, unit: str | None, detail: str = "",
        silent_scope: Mapping[str, object] | None = None,
    ) -> None:
        registration = self._registration
        values = await registration.planes(
            conn, SOURCE_HEALTH, unit=unit, occurred_at=epoch_ms(at_ms),
            own=silent_scope is not None,
        ) if registration else {}
        if silent_scope is not None:
            values.update(silent_scope)
        at = registration.semantic_now() if registration else None
        await conn.execute(sa.insert(SOURCE_HEALTH).values(
            source=source, scope=scope, event=event, outcome=outcome,
            detail=detail, at_ms=at_ms,
            recorded_at=at or datetime.fromtimestamp(self._clock(), tz=UTC), **values,
        ))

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
