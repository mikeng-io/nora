"""Populate the search prefix in committed, keyset-bounded batches."""

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.migrations_runner import OnlinePreparationBatch, online_preparation_attempts


async def backfill_search_short_vector(engine: AsyncEngine) -> None:
    after: tuple[str, str] | None = None
    batch = OnlinePreparationBatch("search short vector")
    while True:
        seek = "AND (graph_id, unit) > (:graph_id, :unit)" if after is not None else ""
        params: dict[str, str] = {"graph_id": after[0], "unit": after[1]} if after else {}
        async for attempt in online_preparation_attempts(batch):
            async with attempt, engine.begin() as conn:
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
                """), {**params, "size": batch.size})).one_or_none()  # noqa: S608 -- fixed keyset clause
        if last is None:
            return
        after = last.graph_id, last.unit
