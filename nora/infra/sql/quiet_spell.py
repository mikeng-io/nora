"""What was said in a room since it was last quiet, read from the record when a look is due."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.engagement import QUIET_LOOK

from .graph_revocations import graph_visible
from .schema import BRIDGE_WORK, MESSAGES

#: How far back one spell is read. A longer talk is read by its newest lines.
_LINES = 40


async def quiet_spell(
    engine: AsyncEngine, *, platform: str, account_key: str, conversation_id: str, row_id: int,
    gap_ms: int,
) -> tuple[str, ...] | None:
    """The words of the spell that ends with the message `row_id`, oldest first. None when the
    room went on after it, when it is gone, or when the spell holds anything that opened no look:
    words of Nora's, or words to her."""
    m, w = MESSAGES.c, BRIDGE_WORK.c
    async with engine.connect() as conn:
        rows = (await conn.execute(sa.select(
            m.id, m.ts, m.body, m.is_nora, (m.hidden_at.is_(None) & graph_visible(MESSAGES)).label(
                "shown")).where(m.platform == platform, m.conversation_id == conversation_id)
            .order_by(m.id.desc()).limit(_LINES))).all()
        if not rows or rows[0].id != row_id or not rows[0].shown:
            return None
        spell = [rows[0]]
        for row in rows[1:]:
            if spell[-1].ts - row.ts >= gap_ms:
                break
            spell.append(row)
        if any(row.is_nora for row in spell):
            return None
        looked = set(await conn.scalars(sa.select(w.payload["message_row_id"].as_integer()).where(
            w.platform == platform, w.account_key == account_key,
            w.conversation_id == conversation_id, w.kind == "turn",
            w.payload["occasion"].as_string() == QUIET_LOOK,
            w.payload["message_row_id"].as_integer().in_([row.id for row in spell]))))
    if looked != {row.id for row in spell}:
        return None
    return tuple(row.body for row in reversed(spell) if row.shown and row.body)
