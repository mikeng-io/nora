"""The intention that waits for an offer: the one whose condition reads the offer's head."""

from __future__ import annotations

from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.infra.sql.cognitive_graph_schema import INTENTION
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.infra.sql.schema import PLATFORM_OBJECT_STATE
from nora.memory.app.offers import WaitingOffer

_I, _HEAD = INTENTION.c, PLATFORM_OBJECT_STATE.c
_STATES = ("open", "ended", "superseded")
#: Each intention beside the offer its condition reads; one that waits for anything else is out.
_HELD = INTENTION.join(PLATFORM_OBJECT_STATE, sa.and_(
    _HEAD.unit == _I.unit, _HEAD.graph_id == _I.done_when["graph_id"].astext,
    _HEAD.source_kind == "offer", _I.done_when_form == "predicate"))


def _holder(offer: str) -> sa.Select[tuple[str, str, str]]:
    """Select the unit, id and state of the open one that waits for it, else of the last."""
    return sa.select(_I.unit, _I.id, _I.state).select_from(_HELD).where(
        _HEAD.graph_id == offer, _I.state.in_(_STATES), visible_to_reads(INTENTION),
    ).order_by(
        sa.func.array_position(sa.literal(list(_STATES), pg.ARRAY(sa.Text)), _I.state),
        _I.asserted_at.desc()).limit(1)


async def hold_open(conn: AsyncConnection, offer: str) -> bool:
    """Whether an open intention waits for the offer, which then stays so until the transaction
    ends. The matcher that ends it takes this row first too, then the offer's head."""
    held = (await conn.execute(
        _holder(offer).with_for_update(read=True, of=INTENTION))).one_or_none()
    return held is not None and held.state == "open"


async def waits_on_offer(conn: AsyncConnection, unit: str, intention: str) -> bool:
    """Whether this open intention waits for an offer's answer."""
    return await conn.scalar(sa.select(_I.id).select_from(_HELD).where(
        _I.unit == unit, _I.id == intention, _I.state == "open", visible_to_reads(INTENTION),
    )) is not None


class SqlOfferHolders:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def holder(self, offer: str) -> tuple[str, str] | None:
        async with self._engine.connect() as conn:
            row = (await conn.execute(_holder(offer))).one_or_none()
        return None if row is None else (row.unit, row.id)

    async def waiting(self, unit: str) -> tuple[WaitingOffer, ...]:
        closes = _HEAD.source_state["close_ms"].astext.cast(sa.BigInteger)
        async with self._engine.connect() as conn:
            rows = (await conn.execute(sa.select(
                _HEAD.graph_id, _I.id, closes.label("close_ms"),
            ).select_from(_HELD).where(
                _I.unit == unit, _I.state == "open", visible_to_reads(INTENTION)))).all()
        return tuple(WaitingOffer(
            row.graph_id, row.id, None if row.close_ms is None
            else datetime.fromtimestamp(row.close_ms / 1000, UTC)) for row in rows)
