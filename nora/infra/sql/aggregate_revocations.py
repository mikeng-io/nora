"""Read the indexed availability of a held Rollup row."""

from collections.abc import Callable
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from sqlalchemy.sql.selectable import NamedFromClause

from nora.infra.sql.graph_revocations import _hidden_presence_keys, _rollup_inputs
from nora.infra.sql.migrations_runner import online_preparation_attempts
from nora.infra.sql.schema import (
    PRESENCE_CORRIDORS,
    PRESENCE_DERIVED_PLACES,
    PRESENCE_STAYS,
    PRESENCE_TRIPS,
)

_STAYS = (PRESENCE_STAYS, "started_ts", "ended_ts")
_TRIPS = (PRESENCE_TRIPS, "started_ts", "ended_ts")
_PLACES = (PRESENCE_DERIVED_PLACES, "first_seen_ts", "last_seen_ts")
_CORRIDORS = (PRESENCE_CORRIDORS, "first_seen_ts", "last_seen_ts")
_MOBILITY_WINDOWS = {
    "day": (_STAYS, _TRIPS),
    "places": (_PLACES,),
    "rhythm": (_STAYS, _PLACES),
    "routes": (_TRIPS, _CORRIDORS),
}


def aggregate_unavailable(table: NamedFromClause, *, unit: Any = None) -> sa.ColumnElement[bool]:
    columns = table.c
    scope = columns.unit if unit is None else sa.func.coalesce(columns.unit, unit)
    native_table = table.original if isinstance(table, sa.Alias) else table
    source = native_table.name if isinstance(native_table, sa.Table) else table.name
    native = (
        sa.cast(columns.id, sa.Text)
        if "id" in columns else
        sa.cast(sa.func.jsonb_build_array(columns.subject_id, columns.place_id), sa.Text)
    )
    return sa.func.nora_aggregate_unavailable(scope, source, native)


def build_needs_rebuild(build: Any) -> sa.ColumnElement[bool]:
    native = str(build) if isinstance(build, int) else sa.cast(build, sa.Text)
    return sa.func.nora_aggregate_unavailable("", "rollup_build", native)


def held_mobility_windows(
    scope: Callable[[sa.Table], sa.ColumnElement[bool]],
    subject: str, arm: str, start: int, end: int,
) -> sa.Select[tuple[int, int]]:
    statements = []
    for table, start_key, end_key in _MOBILITY_WINDOWS[arm]:
        lo, hi = table.c[start_key], table.c[end_key]
        statements.append(sa.select(lo.label("lo"), hi.label("hi")).where(
            scope(table), table.c.subject_id == subject, lo < end, hi >= start,
            aggregate_unavailable(table),
        ))
    windows = sa.union(*statements).subquery()
    return sa.select(windows.c.lo, windows.c.hi).order_by(windows.c.lo, windows.c.hi).limit(40)


async def lock_aggregate_inputs(conn: AsyncConnection) -> None:
    await conn.execute(sa.select(sa.func.pg_advisory_xact_lock(190197)))


async def require_build_current(conn: AsyncConnection, build_id: int) -> None:
    # Certify at commit, after the potentially slow derivation. A concurrent
    # forget either sees the new rows or makes this transaction retry.
    await lock_aggregate_inputs(conn)
    if await conn.scalar(sa.select(build_needs_rebuild(build_id))):
        raise RuntimeError("rollup inputs changed during the build")


async def backfill_aggregate_revocations(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        rows = await _rollup_inputs(conn, modern=True)
        hidden = await _hidden_presence_keys(conn)
        rows += tuple((unit, graph_id, None, at) for unit, graph_id, _, _, at in hidden)
    for unit, graph_id, native, at in rows:
        async for attempt in online_preparation_attempts("aggregate revocation target"):
            async with attempt, engine.begin() as conn:
                await conn.exec_driver_sql("SET LOCAL nora.row_history = 'off'")
                await conn.exec_driver_sql("SET LOCAL lock_timeout = '750ms'")
                await conn.exec_driver_sql("SET LOCAL statement_timeout = '750ms'")
                await conn.execute(sa.text("""
                    SELECT nora_mark_aggregate_target(:unit, :graph_id, :native, :at, false)
                """), {"unit": unit, "graph_id": graph_id, "native": native, "at": at})
    async for attempt in online_preparation_attempts("aggregate preparation marker"):
        async with attempt, engine.begin() as conn:
            await conn.exec_driver_sql("SET LOCAL lock_timeout = '750ms'")
            await conn.exec_driver_sql("SET LOCAL statement_timeout = '750ms'")
            await conn.exec_driver_sql("""
                INSERT INTO graph_aggregate_revocation
                    (unit, family, native_key, build_id, revoked_at, restored)
                VALUES ('', 'preparation', 'complete', 0, clock_timestamp(), false)
                ON CONFLICT DO NOTHING
            """)
