"""Backfill claim revocation keys before activating the indexed read guard."""

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.infra.sql.migrations_runner import OnlinePreparationBusyError, online_preparation_attempts

_SEED_PAGE = sa.text("""
    SELECT seed.unit, seed.id FROM (
        SELECT unit, id FROM claim WHERE state = 'hidden'
        UNION
        SELECT unit, unnest(targets) AS id FROM forget_request WHERE state = 'live'
    ) seed
    JOIN claim c ON (c.unit, c.id) = (seed.unit, seed.id)
    WHERE (CAST(:unit AS text) IS NULL OR (seed.unit, seed.id) > (:unit, :id))
      AND NOT EXISTS (
          SELECT FROM graph_claim_revocation r
          WHERE (r.unit, r.graph_id) = (seed.unit, seed.id)
      )
    ORDER BY seed.unit, seed.id LIMIT 64
""")


async def _page(
    conn: AsyncConnection, after: tuple[str, str] | None,
) -> list[tuple[str, str]]:
    unit, id_ = after or (None, None)
    return [(row.unit, row.id) for row in await conn.execute(_SEED_PAGE, {"unit": unit, "id": id_})]


async def _refresh(conn: AsyncConnection, unit: str, id_: str) -> None:
    await conn.execute(sa.text(
        "SELECT nora_graph_refresh_claim_revocation(:unit, :id)",
    ), {"unit": unit, "id": id_})


async def rebuild_claim_revocations(conn: AsyncConnection) -> None:
    cursor = None
    while page := await _page(conn, cursor):
        for unit, id_ in page:
            await _refresh(conn, unit, id_)
        cursor = page[-1]


async def backfill_claim_revocations(engine: AsyncEngine) -> None:
    cursor = None
    while True:
        async with engine.connect() as conn:
            page = await _page(conn, cursor)
        if not page:
            return
        for unit, id_ in page:
            async for attempt in online_preparation_attempts(f"claim revocations unit lock {unit}"):
                async with attempt, engine.begin() as conn:
                    locked = await conn.scalar(sa.select(sa.func.pg_try_advisory_xact_lock(
                        sa.func.hashtextextended(unit, 190193),
                    )))
                    if not locked:
                        raise OnlinePreparationBusyError
                    await conn.execute(sa.text("SET LOCAL nora.row_history = 'off'"))
                    await conn.execute(sa.text("SET LOCAL lock_timeout = '750ms'"))
                    await conn.execute(sa.text("SET LOCAL statement_timeout = '750ms'"))
                    await _refresh(conn, unit, id_)
        cursor = page[-1]
