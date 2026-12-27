"""What the record says of a running installation as a whole: the code it started with last, and
when somebody last wrote in a platform's rooms."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.graph_revocations import visible_message_parent
from nora.infra.sql.schema import DEPLOY_REVISION, MESSAGES
from nora.infra.sql.settings import Stored


@dataclass(frozen=True)
class Running:
    """One start of Nora's; its version and its settings are None where it did not say."""

    version: str | None
    started_at: datetime
    settings: Stored | None = None


class SqlSetupReads:
    """Every read raises when the database cannot be read."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def running(self) -> Running | None:
        """What Nora started with last."""
        d = DEPLOY_REVISION.c
        async with self._engine.connect() as conn:
            row = (await conn.execute(sa.select(
                d.version, d.started_at, d.settings,
            ).order_by(d.started_at.desc(), d.id.desc()).limit(1))).one_or_none()
        return None if row is None else Running(row.version, row.started_at, row.settings)

    async def last_messages(self, rooms: Mapping[str, Collection[str]]) -> dict[str, int]:
        """The newest message of anybody but Nora in the given rooms of each platform, in ms."""
        chats = [(platform, chat) for platform, ids in rooms.items() for chat in ids]
        if not chats:
            return {}
        room = sa.values(sa.column("platform", sa.Text), sa.column("chat", sa.Text),
                         name="room").data(chats)
        m = MESSAGES.c
        # The index gives each room's newest first, so no room is counted through.
        newest = sa.select(m.ts).where(
            m.conversation_id == room.c.chat, m.platform == room.c.platform, m.is_nora == 0,
            visible_message_parent(),
        ).order_by(m.ts.desc()).limit(1).lateral("newest")
        async with self._engine.connect() as conn:
            told = await conn.execute(sa.select(room.c.platform, sa.func.max(newest.c.ts)).join(
                newest, sa.true()).group_by(room.c.platform))
            return {platform: int(at) for platform, at in told}
