"""Repair registry routes from held rows or retained tombstone provenance."""

from collections.abc import Mapping
from contextlib import nullcontext
from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.infra.sql.history import CAPTURE_SETTING
from nora.infra.sql.migrations_runner import OnlinePreparationBatch, online_preparation_attempts
from nora.memory import AGGREGATE_FAMILIES, ITEM_SOURCES

_KINDS = ("claim", "edge", "entity", "intention")
_ROUTES = {
    **{name: (name, "id") for name in _KINDS},
    **dict.fromkeys(ITEM_SOURCES, ("item", "graph_id")),
    **dict.fromkeys(AGGREGATE_FAMILIES, ("aggregate", "graph_id")),
}
_BATCH_SIZE = 500
_STAGE_SIZE = 8192


@dataclass(frozen=True)
class RouteCounts:
    missing: int
    ambiguous: int


class RegistryRoutesUnavailableError(ValueError):
    def __init__(self, counts: RouteCounts) -> None:
        super().__init__(
            f"registry routes unavailable: {counts.missing} missing, {counts.ambiguous} ambiguous"
        )


async def _stage_page(
    conn: AsyncConnection, query: str, params: Mapping[str, object], *, seek: str, online: bool,
) -> None:
    first = sa.text(query.replace("/* seek */", ""))
    next_page = sa.text(query.replace("/* seek */", seek))
    cursor = None
    tx = conn.begin if online else nullcontext
    while True:
        async with tx():
            bindings = {**params, "size": _STAGE_SIZE}
            if cursor is not None:
                bindings.update(after_first=cursor[0], after_second=cursor[1])
            page = (await conn.execute(first if cursor is None else next_page,
                                       bindings)).one_or_none()
        if page is None:
            return
        cursor = tuple(page)


async def _stage(conn: AsyncConnection, *, online: bool = False) -> bool:
    tx = conn.begin if online else nullcontext
    async with tx():
        if not await conn.scalar(sa.text(
            "SELECT EXISTS (SELECT 1 FROM registry WHERE table_name IS NULL)"
        )):
            return False
        present = set(await conn.scalars(sa.text("""
            SELECT name FROM unnest(CAST(:routes AS text[])) AS names(name)
            WHERE to_regclass(name) IS NOT NULL
        """), {"routes": list(_ROUTES)}))
        await conn.execute(sa.text("""
            CREATE TEMP TABLE registry_route_candidates (
                id text NOT NULL, unit text NOT NULL, table_name text NOT NULL,
                PRIMARY KEY (id, unit, table_name)
            )
        """))
    for table, (kind, key) in _ROUTES.items():
        if table not in present:
            continue
        query = f"""
            WITH page AS MATERIALIZED (
                SELECT DISTINCT unit, "{key}" AS id FROM "{table}"
                 WHERE unit IS NOT NULL AND "{key}" IS NOT NULL
                   /* seek */
                 ORDER BY unit, id LIMIT :size
            ), staged AS (
                INSERT INTO pg_temp.registry_route_candidates (id, unit, table_name)
                SELECT p.id, p.unit, :table_name FROM page p JOIN registry r USING (id, unit)
                 WHERE r.kind = :kind AND r.table_name IS NULL
                ON CONFLICT DO NOTHING
            )
            SELECT unit, id FROM page ORDER BY unit DESC, id DESC LIMIT 1
        """  # noqa: S608 -- closed registration catalog
        await _stage_page(conn, query, {"table_name": table, "kind": kind},
                          seek=f'AND (unit, "{key}") > (:after_first, :after_second)',
                          online=online)

    # A pruned source can survive only in history. Retain the unit and typed graph ID.
    await _stage_page(conn, """
        WITH page AS MATERIALIZED (
            SELECT id, unit, kind FROM registry
             WHERE table_name IS NULL AND state = 'tombstoned'
               /* seek */
             ORDER BY id, unit LIMIT :size
        ), staged AS (
            INSERT INTO pg_temp.registry_route_candidates (id, unit, table_name)
            SELECT r.id, r.unit, h.table_name FROM page r JOIN row_history h
              ON (h.image->>'unit', coalesce(h.image->>'graph_id', h.image->>'id')) =
                 (r.unit, r.id)
             AND h.image->>'graph_id' = r.id
             AND ((r.kind = 'item' AND h.table_name = ANY(:items))
               OR (r.kind = 'aggregate' AND h.table_name = ANY(:aggregates)))
            ON CONFLICT DO NOTHING
        )
        SELECT id, unit FROM page ORDER BY id DESC, unit DESC LIMIT 1
    """, {"items": list(ITEM_SOURCES), "aggregates": list(AGGREGATE_FAMILIES)},
        seek="AND (id, unit) > (:after_first, :after_second)", online=online)
    async with tx():
        row = (await conn.execute(sa.text("""
            SELECT count(*) FILTER (WHERE c.routes IS NULL) AS missing,
                   count(*) FILTER (WHERE c.routes > 1) AS ambiguous
              FROM registry r
              LEFT JOIN (
                  SELECT id, unit, count(*) AS routes FROM pg_temp.registry_route_candidates
                   GROUP BY id, unit
              ) c USING (id, unit)
             WHERE r.table_name IS NULL
        """))).one()
        if row.missing or row.ambiguous:
            raise RegistryRoutesUnavailableError(RouteCounts(row.missing, row.ambiguous))
        return True


async def _apply_batch(
    conn: AsyncConnection, cursor: tuple[str, str] | None, *, size: int = _BATCH_SIZE,
) -> tuple[tuple[str, str] | None, int]:
    await conn.execute(sa.text(f"SET LOCAL {CAPTURE_SETTING} = 'off'"))
    await conn.execute(sa.text("SET LOCAL lock_timeout = '750ms'"))
    seek = "WHERE (id, unit) > (:after_id, :after_unit)" if cursor is not None else ""
    params: dict[str, str | int] = {"batch_size": size}
    if cursor is not None:
        params.update(after_id=cursor[0], after_unit=cursor[1])
    statement = sa.text(f"""
        WITH batch AS MATERIALIZED (
            SELECT id, unit, table_name FROM pg_temp.registry_route_candidates
             {seek}
             ORDER BY id, unit LIMIT :batch_size
        ), changed AS (
            UPDATE registry r SET table_name = b.table_name FROM batch b
             WHERE (r.id, r.unit) = (b.id, b.unit) AND r.table_name IS NULL
               AND r.id = ANY(ARRAY(SELECT id FROM batch))
            RETURNING r.id
        )
        SELECT id, unit, (SELECT count(*) FROM changed) AS changed
          FROM batch ORDER BY id DESC, unit DESC LIMIT 1
    """)  # noqa: S608 -- keyset clause is constant
    result = (await conn.execute(statement, params)).one_or_none()
    if result is None:
        return None, 0
    return (result.id, result.unit), result.changed


async def restore_routes(conn: AsyncConnection) -> None:
    """Derive routes missing from old held images inside the restore transaction."""
    if await _stage(conn):
        cursor, _ = await _apply_batch(conn, None)
        while cursor is not None:
            cursor, _ = await _apply_batch(conn, cursor)
        await conn.execute(sa.text("DROP TABLE pg_temp.registry_route_candidates"))


async def backfill_routes(engine: AsyncEngine) -> int:
    """Run before cutover. Committed batches are skipped on a retry."""
    changed = 0
    async with engine.connect() as conn:
        try:
            if not await _stage(conn, online=True):
                return changed
            cursor = None
            batch = OnlinePreparationBatch("registry routes")
            while True:
                async for attempt in online_preparation_attempts(batch):
                    async with attempt, conn.begin():
                        await conn.execute(sa.text("SET LOCAL statement_timeout = '750ms'"))
                        next_cursor, count = await _apply_batch(conn, cursor, size=batch.size)
                cursor = next_cursor
                changed += count
                if cursor is None:
                    return changed
        finally:
            async with conn.begin():
                await conn.execute(sa.text(
                    "DROP TABLE IF EXISTS pg_temp.registry_route_candidates"
                ))


async def backfill_search_planes(engine: AsyncEngine) -> int:
    """Refresh only old search entries, committing the revocation fence by batch."""
    changed = 0
    batch = OnlinePreparationBatch("search planes")
    async with engine.connect() as conn:
        while True:
            async for attempt in online_preparation_attempts(batch):
                async with attempt, conn.begin():
                    await conn.execute(sa.text("SET LOCAL lock_timeout = '750ms'"))
                    await conn.execute(sa.text("SET LOCAL statement_timeout = '750ms'"))
                    updated = await conn.scalar(sa.text("""
                    SELECT count(nora_graph_search_refresh(unit, graph_id, route))
                      FROM (
                          SELECT s.unit, s.graph_id, r.table_name AS route
                            FROM graph_search s
                            JOIN registry r ON (r.id, r.unit) = (s.graph_id, s.unit)
                           WHERE s.table_name IS NULL
                           ORDER BY s.graph_id, s.unit LIMIT :batch_size
                      ) batch
                """), {"batch_size": batch.size})
            if not updated:
                return changed
            changed += updated
