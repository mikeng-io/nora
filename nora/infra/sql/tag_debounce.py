"""Hydrate once at startup because awaiting a read between admission and enqueue would let
concurrent tags see the same queue depth. Persist only allowed tags. Times are epoch ms on the
wall clock: a monotonic value has a per-process epoch, so a stored one is not a time.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.engine import sql_clock

from .schema import TAG_DEBOUNCE_STATE


class SqlTagDebounceStore:
    """`__init__(self, engine)` and nothing else — `SqlStandingStore`'s
    affordance, for the same reason."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def read_all(self) -> list[tuple[str, str, int]]:
        """Read after pruning so hydration loads only timestamps that can still affect admission."""
        stmt = sa.select(
            TAG_DEBOUNCE_STATE.c.platform,
            TAG_DEBOUNCE_STATE.c.conversation_id,
            TAG_DEBOUNCE_STATE.c.last_allowed_at,
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return [(r.platform, r.conversation_id, int(r.last_allowed_at)) for r in rows]

    async def prune_before(self, *, before_ms: int) -> int:
        """Drop only windows already elapsed under the caller's interval because newer rows
        still influence admission.
        """
        stmt = sa.delete(TAG_DEBOUNCE_STATE).where(
            TAG_DEBOUNCE_STATE.c.last_allowed_at < before_ms
        )
        async with self._engine.begin() as conn:
            result = await conn.execute(stmt)
        return int(result.rowcount or 0)

    async def record_allowed(
        self, *, platform: str, conversation_id: str, at_ms: int
    ) -> None:
        """Stamp allowed tags only because persisting blocked attempts would let a burst starve
        the conversation indefinitely.
        """
        stmt = pg_insert(TAG_DEBOUNCE_STATE).values(
            platform=platform, conversation_id=conversation_id,
            last_allowed_at=at_ms,
        )
        async with self._engine.begin() as conn:
            await conn.execute(stmt.on_conflict_do_update(
                index_elements=[
                    TAG_DEBOUNCE_STATE.c.platform,
                    TAG_DEBOUNCE_STATE.c.conversation_id,
                ],
                set_={
                    "last_allowed_at": stmt.excluded.last_allowed_at,
                    "updated_at": sql_clock(conn, sa.func.now()),
                },
            ))
