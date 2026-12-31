"""What the queue knows of a room that went quiet: which messages opened a look, and whether one is
still on its way into the record."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.engagement import QUIET_LOOK

from .bridge_store import WORK_UNFINISHED
from .schema import BRIDGE_EVENT, BRIDGE_WORK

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


async def message_on_its_way(
    engine: AsyncEngine, *, platform: str, conversation_id: str,
) -> bool:
    """Whether the room has a message that was accepted and is not in the record yet. An edit or a
    reaction is no new message."""
    w, e = BRIDGE_WORK.c, BRIDGE_EVENT.c
    said = w.payload[("envelope", "message")]
    async with engine.connect() as conn:
        return bool(await conn.scalar(sa.select(sa.exists().where(
            w.state.in_(WORK_UNFINISHED), w.kind == "ingest", w.platform == platform,
            w.conversation_id == conversation_id, e.id == w.event_id,
            e.payload["message_row_id"].astext.is_(None), e.payload["ingest_ended"].is_(None),
            said["timestamp"].astext.is_not(None), said["edit_of"].astext.is_(None)))))
