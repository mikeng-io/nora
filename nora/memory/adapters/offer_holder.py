"""The intention that waits for an offer: the one whose condition reads the offer's head."""

from __future__ import annotations

from collections.abc import Collection

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.infra.sql.cognitive_graph_schema import INTENTION
from nora.infra.sql.cognitive_graph_store import visible_to_reads

_I = INTENTION.c
_STATES = ("open", "ended", "superseded")
_OFFER = _I.done_when["graph_id"].astext


def _holder(unit: str, offer: str) -> sa.Select[tuple[str, str]]:
    """Select the id and state of the open one that waits for it, else of the last that did."""
    return sa.select(_I.id, _I.state).where(
        _I.unit == unit, _I.state.in_(_STATES), _I.done_when_form == "predicate",
        offer == _OFFER, visible_to_reads(INTENTION),
    ).order_by(
        sa.func.array_position(sa.literal(list(_STATES), pg.ARRAY(sa.Text)), _I.state),
        _I.asserted_at.desc()).limit(1)


async def hold_open(conn: AsyncConnection, unit: str, offer: str) -> bool:
    """Whether an open intention waits for the offer, which then stays so until the transaction
    ends. The matcher that ends it takes this row first too, then the offer's head."""
    held = (await conn.execute(_holder(unit, offer).with_for_update(read=True))).one_or_none()
    return held is not None and held.state == "open"


class SqlOfferHolders:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def holder(self, unit: str, offer: str) -> str | None:
        async with self._engine.connect() as conn:
            return await conn.scalar(_holder(unit, offer))

    async def waiting(
        self, unit: str, limit: int, *, intentions: Collection[str] | None = None,
    ) -> tuple[tuple[str, str], ...]:
        among = sa.true() if intentions is None else _I.id.in_(sorted(intentions))
        async with self._engine.connect() as conn:
            rows = (await conn.execute(sa.select(_OFFER, _I.id).where(
                _I.unit == unit, _I.state == "open", _I.done_when_form == "predicate", among,
                visible_to_reads(INTENTION),
            ).order_by(_I.asserted_at.desc(), _I.id).limit(limit))).all()
        return tuple((offer, intention) for offer, intention in rows)
