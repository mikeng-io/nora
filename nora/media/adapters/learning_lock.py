"""One learning run at a time, whichever process starts it."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

_KEY = 0x6E6F7261_66616365  # "noraface"


class LearningLock:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    @asynccontextmanager
    async def __call__(self) -> AsyncIterator[bool]:
        """Whether this process holds the turn, which ends with the block or its connection."""
        conn = await self._engine.connect()
        try:
            held = bool(await conn.scalar(sa.select(sa.func.pg_try_advisory_lock(_KEY))))
            await conn.commit()
            yield held
            if held:
                await conn.execute(sa.select(sa.func.pg_advisory_unlock(_KEY)))
                await conn.commit()
        except BaseException:
            # A pooled connection keeps a session lock: never hand one back still holding it.
            await conn.invalidate()
            raise
        finally:
            await conn.close()
