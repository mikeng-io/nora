"""What the record says of a running installation as a whole: the code it started with last, and
when somebody last wrote in a platform's rooms."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.schema import DEPLOY_REVISION


class SqlSetupReads:
    """Every read raises when the database cannot be read."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine, self._record = engine, SqlRecordStore(engine)

    async def running(self) -> tuple[str | None, datetime] | None:
        """The version Nora started with last, where it was recorded, and when that was."""
        d = DEPLOY_REVISION.c
        async with self._engine.connect() as conn:
            row = (await conn.execute(sa.select(d.version, d.started_at).order_by(
                d.started_at.desc(), d.id.desc()).limit(1))).one_or_none()
        return None if row is None else (row.version, row.started_at)

    async def last_messages(self, rooms: Mapping[str, Collection[str]]) -> dict[str, int]:
        """The newest message of anybody but Nora in the given rooms of each platform, in ms."""
        newest: dict[str, int] = {}
        for platform, chat in sorted({(p, chat) for p, chats in rooms.items() for chat in chats}):
            seen = await self._record.room_activity(
                conversation_id=chat, platform=platform, since_ts=0)
            if seen.last_ts is not None:
                newest[platform] = max(seen.last_ts, newest.get(platform, seen.last_ts))
        return newest
