"""Which messages opened a quiet look, by the queue its looks wait in."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.engagement import QUIET_LOOK

from .schema import BRIDGE_WORK

#: How far back they are searched for, over the work of every room: a fixed cost however long the
#: history is. A spell that reaches further has no look.
_WORK_ROWS = 2000


async def messages_with_looks(
    engine: AsyncEngine, *, platform: str, conversation_id: str, until: int,
) -> frozenset[int]:
    """The record's ids of the room's messages that opened one, up to the work row `until`."""
    w = BRIDGE_WORK.c
    async with engine.connect() as conn:
        return frozenset(await conn.scalars(sa.select(
            w.payload["message_row_id"].as_integer()).where(
                w.id.between(until - _WORK_ROWS, until), w.platform == platform,
                w.conversation_id == conversation_id, w.kind == "turn",
                w.payload["occasion"].as_string() == QUIET_LOOK)))
