"""What was said in a room since it was last quiet, read from the record when a look is due."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.engagement import QUIET_LOOK

from .graph_revocations import graph_visible
from .schema import BRIDGE_WORK, MESSAGES

#: How far back one spell is read. A longer talk is read by its newest lines.
_LINES = 40
#: How far back the looks that its lines opened are searched for, over the work of every room: a
#: fixed cost however long the history is. A spell that reaches further has no look.
_WORK_ROWS = 2000


async def quiet_spell(
    engine: AsyncEngine, *, platform: str, conversation_id: str, row_id: int, work_id: int,
    gap_ms: int,
) -> tuple[str, ...] | None:
    """The words of the spell that ends with the message `row_id`, whose look is `work_id`, oldest
    first. None when the room went on after it, when it is gone, or when the spell holds anything
    that opened no look: words of Nora's, or words to her."""
    m, w = MESSAGES.c, BRIDGE_WORK.c
    shown = (m.hidden_at.is_(None) & graph_visible(MESSAGES)).label("shown")
    async with engine.connect() as conn:
        rows = (await conn.execute(sa.select(m.id, m.ts, m.body, shown).where(
            m.platform == platform, m.conversation_id == conversation_id,
        ).order_by(m.ts.desc(), m.id.desc()).limit(_LINES))).all()
        rows = sorted(rows, key=lambda row: -row.id)  # as they arrived, whatever a sender's clock
        if not rows or rows[0].id != row_id or not rows[0].shown:
            return None
        spell = [rows[0]]
        for row in rows[1:]:
            if spell[-1].ts - row.ts >= gap_ms:
                break
            spell.append(row)
        looked = set(await conn.scalars(sa.select(w.payload["message_row_id"].as_integer()).where(
            w.id.between(work_id - _WORK_ROWS, work_id), w.platform == platform,
            w.conversation_id == conversation_id, w.kind == "turn",
            w.payload["occasion"].as_string() == QUIET_LOOK)))
    if not {row.id for row in spell} <= looked:
        return None
    return tuple(row.body for row in reversed(spell) if row.shown and row.body)
