"""What the queue knows of a room that went quiet: which messages owe a look, and whether
something of it still waits."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.engagement import QUIET_LOOK

from .bridge_store import WORK_UNFINISHED
from .schema import BRIDGE_WORK

#: How far back they are searched for, over the work of every room: a fixed cost however long the
#: history is. A spell that reaches further has no look.
_WORK_ROWS = 2000


async def messages_with_looks(
    engine: AsyncEngine, *, platform: str, conversation_id: str, until: int,
) -> frozenset[int]:
    """The record's ids of the room's messages that owe one, up to the work row `until`. One that
    was edited into a call since then owes none."""
    w, call = BRIDGE_WORK.c, BRIDGE_WORK.alias().c
    said = ("message", "timestamp")
    called = sa.exists().where(
        call.id > w.id, call.kind == "turn", call.platform == w.platform,
        call.conversation_id == w.conversation_id,
        call.payload[said].astext == w.payload[said].astext)
    async with engine.connect() as conn:
        return frozenset(await conn.scalars(sa.select(
            w.payload["message_row_id"].as_integer()).where(
                w.id.between(until - _WORK_ROWS, until), w.platform == platform,
                w.conversation_id == conversation_id, w.kind == QUIET_LOOK, ~called)))


async def room_goes_on(engine: AsyncEngine, *, platform: str, conversation_id: str) -> bool:
    """Whether the queue still has words for the room, new or edited, or a call to answer. A
    reaction is no words."""
    w = BRIDGE_WORK.c
    said = w.payload[("envelope", "message")]
    async with engine.connect() as conn:
        return bool(await conn.scalar(sa.select(sa.exists().where(
            w.state.in_(WORK_UNFINISHED), w.platform == platform,
            w.conversation_id == conversation_id, sa.or_(w.kind == "turn", sa.and_(
                w.kind == "ingest", said["timestamp"].astext.is_not(None),
                said["touch"].astext.is_(None)))))))
