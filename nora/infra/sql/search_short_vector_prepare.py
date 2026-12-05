"""Populate the search prefix in committed, keyset-bounded batches."""

import asyncio
import time

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

_PAGE_SIZE = 256
_LOCK_RETRY_SECONDS = 30


async def backfill_search_short_vector(engine: AsyncEngine) -> None:
    after: tuple[str, str] | None = None
    deadline = time.monotonic() + _LOCK_RETRY_SECONDS
    while True:
        seek = "AND (graph_id, unit) > (:graph_id, :unit)" if after is not None else ""
        params: dict[str, str] = {"graph_id": after[0], "unit": after[1]} if after else {}
        try:
            async with engine.begin() as conn:
                await conn.exec_driver_sql("SET LOCAL nora.row_history = 'off'")
                await conn.exec_driver_sql("SET LOCAL lock_timeout = '750ms'")
                await conn.exec_driver_sql("SET LOCAL statement_timeout = '750ms'")
                # Assigning the prefix fires the same projection trigger as a live embedding write.
                last = (await conn.execute(sa.text(f"""
                    WITH page AS MATERIALIZED (
                        SELECT graph_id, unit FROM graph_search
                        WHERE embedding IS NOT NULL AND embedding_prefix IS NULL {seek}
                        ORDER BY graph_id, unit LIMIT :size
                    ), populated AS (
                        UPDATE graph_search s SET embedding_prefix = NULL FROM page p
                        WHERE (s.graph_id, s.unit) = (p.graph_id, p.unit)
                          AND s.embedding IS NOT NULL AND s.embedding_prefix IS NULL
                        RETURNING s.graph_id
                    )
                    SELECT graph_id, unit FROM page ORDER BY graph_id DESC, unit DESC LIMIT 1
                """), {**params, "size": _PAGE_SIZE})).one_or_none()  # noqa: S608 -- fixed keyset clause
        except sa.exc.DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) != "55P03" or time.monotonic() >= deadline:
                raise
            await asyncio.sleep(0.25)
            continue
        if last is None:
            return
        after = last.graph_id, last.unit
        deadline = time.monotonic() + _LOCK_RETRY_SECONDS
