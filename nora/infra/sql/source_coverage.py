"""The bounded reads every coverage decision makes, live or replayed."""

from datetime import UTC, datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.rollup import HealthRow
from nora.domain.source_coverage import CoverageReference
from nora.infra.sql.schema import SOURCE_HEALTH

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_TEXTS = ARRAY(sa.Text)


def epoch_millis(at: datetime) -> int:
    """`at` in whole ms, rounded down without a float."""
    return (at - _EPOCH) // timedelta(milliseconds=1)


def admitted_to(unit: str, readings: Any = SOURCE_HEALTH) -> sa.ColumnElement[bool]:
    """Readings the unit was admitted to when they were taken. Unplaced ones match no unit."""
    admitted: sa.ColumnElement[bool] = readings.c.units.op("@>", is_comparison=True)(
        sa.cast(sa.literal([unit], _TEXTS), _TEXTS))
    return admitted


def collector_readings(readings: Any = SOURCE_HEALTH) -> sa.ColumnElement[bool]:
    """Readings a collector may use for its own fold, before any unit is known. One denied to
    every unit is held but used by nobody."""
    held: sa.ColumnElement[bool] = readings.c.units.is_distinct_from(
        sa.cast(sa.literal([], _TEXTS), _TEXTS))
    return held


async def latest_outcome(
    conn: AsyncConnection, unit: str, source: str, scope: str, *, through_ms: Any,
    recorded_by: datetime | None = None,
) -> str | None:
    """The newest outcome the unit may use at or before `through_ms`."""
    h = SOURCE_HEALTH.c
    stmt = sa.select(h.outcome).where(
        admitted_to(unit), h.source == source, h.scope == scope, h.at_ms <= through_ms,
    ).order_by(h.at_ms.desc(), h.id.desc()).limit(1)
    if recorded_by is not None:
        stmt = stmt.where(h.recorded_at <= recorded_by)
    outcome: str | None = await conn.scalar(stmt)
    return outcome


async def coverage_rows(
    conn: AsyncConnection, reference: CoverageReference, *, unit: str | None,
) -> list[HealthRow]:
    """Each source's readings inside the interval, with its nearest neighbour on either side,
    as recorded by the watermark. `unit` None is the collector's own proof."""
    h = SOURCE_HEALTH.c
    held = (
        collector_readings() if unit is None else admitted_to(unit),
        h.recorded_at <= _EPOCH + timedelta(milliseconds=reference.recorded_ms),
    )
    newest, horizon = min(reference.to_ms, reference.observed_ms), reference.reads_to_ms
    selects = []
    for source, scope in reference.sources:
        mine = sa.select(SOURCE_HEALTH).where(h.source == source, h.scope == scope, *held)
        selects += [
            mine.where(h.at_ms < reference.from_ms)
            .order_by(h.at_ms.desc(), h.id.desc()).limit(1),
            mine.where(h.at_ms >= reference.from_ms, h.at_ms <= newest),
            mine.where(h.at_ms > reference.to_ms, h.at_ms <= horizon)
            .order_by(h.at_ms, h.id).limit(1),
        ]
    if not selects:
        return []
    found = sa.union_all(*(sa.select(part.subquery()) for part in selects)).subquery()
    rows = await conn.execute(sa.select(
        found.c.source, found.c.scope, found.c.event, found.c.outcome, found.c.at_ms,
    ).order_by(found.c.at_ms, found.c.source, found.c.scope, found.c.id))
    return [HealthRow(*row) for row in rows]
