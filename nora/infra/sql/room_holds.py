"""`RoomHolds` over SQLAlchemy Core: one row per held room in `room_hold`, or per held unit or
operation identity in `work_hold`, compared on Postgres's clock. Each statement is one row in its
own transaction, so renewals and releases never deadlock, and no connection is held between them.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.infra.sql.compute_jobs import LEASE_SECONDS
from nora.infra.sql.schema import ROOM_HOLD, WORK_HOLD

_HOLD = ROOM_HOLD.c


async def room_held(conn: AsyncConnection, room: str) -> bool:
    """Whether any acquisition holds `room` now, read on the caller's connection."""
    found = await conn.scalar(sa.select(sa.literal(1)).where(
        _HOLD.room == room, _HOLD.held_until >= sa.func.now()))
    return found is not None


async def work_held(conn: AsyncConnection, work: str) -> bool:
    """`room_held` for a unit or an operation identity."""
    found = await conn.scalar(sa.select(sa.literal(1)).where(
        WORK_HOLD.c.work == work, WORK_HOLD.c.held_until >= sa.func.now()))
    return found is not None


class SqlRoomHolds:
    """Satisfies `nora.domain.room_hold.RoomHolds`; `work=True` holds units and identities."""

    def __init__(
        self, engine: AsyncEngine, *, seconds: float = LEASE_SECONDS, work: bool = False,
    ) -> None:
        self._engine = engine
        self.seconds = seconds
        self._table = WORK_HOLD if work else ROOM_HOLD
        self._key = self._table.c.work if work else self._table.c.room

    def _until(self) -> Any:
        # The statement's time, so a take that waited on a racing peer's row starts after it.
        return sa.func.clock_timestamp() + sa.literal(timedelta(seconds=self.seconds), sa.Interval)

    async def take(self, room: str, holder: str, *, replaces: str | None = None) -> bool:
        """Hold a free or expired room, or one this process handed to `holder` from `replaces`."""
        table = self._table
        insert = pg.insert(table).values(
            {self._key.name: room, "holder": holder, "held_until": self._until()})
        c = table.c
        free = c.held_until < sa.func.now()
        if replaces is not None:
            free = sa.or_(free, c.holder == replaces)
        stmt = insert.on_conflict_do_update(
            index_elements=[self._key],
            set_={"holder": insert.excluded.holder, "held_until": insert.excluded.held_until},
            where=free,
        ).returning(c.holder)
        async with self._engine.begin() as conn:
            return (await conn.execute(stmt)).first() is not None

    async def renew(self, room: str, holder: str) -> bool:
        """Extend a hold that has not expired; an expired one is lost even if nobody took it."""
        table = self._table
        stmt = (
            sa.update(table)
            .where(self._key == room, table.c.holder == holder,
                   table.c.held_until >= sa.func.now())
            .values(held_until=self._until()).returning(self._key)
        )
        async with self._engine.begin() as conn:
            return (await conn.execute(stmt)).first() is not None

    async def release(self, room: str, holder: str) -> None:
        table = self._table
        async with self._engine.begin() as conn:
            await conn.execute(sa.delete(table).where(self._key == room, table.c.holder == holder))

    async def last_holder(self, room: str) -> str | None:
        """Who took it last and never gave it back, whether or not that hold still runs."""
        async with self._engine.connect() as conn:
            if self._table is ROOM_HOLD:
                last = await conn.scalar(
                    sa.select(ROOM_HOLD.c.holder).where(ROOM_HOLD.c.room == room))
            else:
                last = await conn.scalar(
                    sa.select(WORK_HOLD.c.holder).where(WORK_HOLD.c.work == room))
            return None if last is None else str(last)

    async def held(self, room: str) -> bool:
        async with self._engine.connect() as conn:
            if self._table is ROOM_HOLD:
                return await room_held(conn, room)
            return await work_held(conn, room)
