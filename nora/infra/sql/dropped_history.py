"""Take the history of tables that a migration dropped, a little at a time while Nora works.

It can be gigabytes, for which no start should wait. A stop loses nothing: what is left is found
again by the next round."""

from __future__ import annotations

import asyncio

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

#: A batch is a transaction of its own of some milliseconds; the pause leaves the disk to others.
BATCH_ROWS = 2_000
PAUSE_SECONDS = 0.5

_FORGET = sa.text("SELECT nora_forget_dropped_history(:most)")


class DroppedHistory:
    def __init__(self, engine: AsyncEngine, *, batch_rows: int = BATCH_ROWS,
                 pause_seconds: float = PAUSE_SECONDS) -> None:
        self._engine = engine
        self._batch_rows = batch_rows
        self._pause_seconds = pause_seconds

    async def prune_all(self) -> int:
        """Batches until none is left, and how many rows went."""
        gone = 0
        while True:
            async with self._engine.begin() as conn:
                taken = await conn.scalar(_FORGET, {"most": self._batch_rows}) or 0
            gone += taken
            if taken < self._batch_rows:
                return gone
            await asyncio.sleep(self._pause_seconds)
