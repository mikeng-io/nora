"""`RoomHolds` over SQLAlchemy Core: one `room_hold` row per held room, compared on Postgres's
clock. Each statement is one row in its own transaction, so renewals and releases never deadlock,
and no connection is held between them.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.infra.sql.compute_jobs import LEASE_SECONDS
from nora.infra.sql.schema import ROOM_HOLD

_HOLD = ROOM_HOLD.c


def _live() -> Any:
    return _HOLD.held_until >= sa.func.now()


async def room_held(conn: AsyncConnection, room: str) -> bool:
    """Whether any acquisition holds `room` now, read on the caller's connection."""
    found = await conn.scalar(sa.select(sa.literal(1)).where(_HOLD.room == room, _live()))
    return found is not None


class SqlRoomHolds:
    """Satisfies `nora.domain.room_hold.RoomHolds`."""

    def __init__(self, engine: AsyncEngine, *, seconds: float = LEASE_SECONDS) -> None:
        self._engine = engine
        self.seconds = seconds

    def _until(self) -> Any:
        # The statement's time, so a take that waited on a racing peer's row starts after it.
        return sa.func.clock_timestamp() + sa.literal(timedelta(seconds=self.seconds), sa.Interval)

    async def take(self, room: str, holder: str, *, replaces: str | None = None) -> bool:
        """Hold a free or expired room, or one this process handed to `holder` from `replaces`."""
        insert = pg.insert(ROOM_HOLD).values(room=room, holder=holder, held_until=self._until())
        free = _HOLD.held_until < sa.func.now()
        if replaces is not None:
            free = sa.or_(free, _HOLD.holder == replaces)
        stmt = insert.on_conflict_do_update(
            index_elements=[_HOLD.room],
            set_={"holder": insert.excluded.holder, "held_until": insert.excluded.held_until},
            where=free,
        ).returning(_HOLD.holder)
        async with self._engine.begin() as conn:
            return (await conn.execute(stmt)).first() is not None

    async def renew(self, room: str, holder: str) -> bool:
        """Extend a hold that has not expired; an expired one is lost even if nobody took it."""
        stmt = (
            sa.update(ROOM_HOLD)
            .where(_HOLD.room == room, _HOLD.holder == holder, _live())
            .values(held_until=self._until()).returning(_HOLD.room)
        )
        async with self._engine.begin() as conn:
            return (await conn.execute(stmt)).first() is not None

    async def release(self, room: str, holder: str) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(
                sa.delete(ROOM_HOLD).where(_HOLD.room == room, _HOLD.holder == holder))

    async def held(self, room: str) -> bool:
        async with self._engine.connect() as conn:
            return await room_held(conn, room)
