"""The claims that lack a part the reviser may give them, and the write that gives it."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.cognitive_graph_schema import CLAIM
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.infra.sql.graph_revocations import lock_claim_unit
from nora.infra.sql.item_registration import of_units_on
from nora.memory.adapters.subject_claims import _content_text
from nora.memory.app.reviser import ClaimToRevise
from nora.memory.domain.claim_parts import WITH_PARTS, ClaimParts
from nora.memory.domain.row_sources import rooms_of

STANDS = ("live", "awaiting_weighing")


class SqlClaimsToRevise:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def to_revise(self, limit: int) -> Sequence[ClaimToRevise]:
        """The newest first, for those are what people look at. One that was looked at is not
        due again: a new version of it is another row."""
        c = CLAIM.c
        async with self._engine.connect() as conn:
            rows = (await conn.execute(sa.select(
                c.unit, c.id, c.part, c.content, c.exposure, c.origin_room, c.lineage,
                c.identities, c.valid_to,
                sa.func.coalesce(c.occurred_at, c.asserted_at).label("told"),
            ).where(
                of_units_on(self._engine, c.unit),
                c.part.in_(WITH_PARTS), c.state.in_(STANDS), c.parts_checked_at.is_(None),
                sa.or_(c.title.is_(None), c.summary.is_(None),
                       sa.and_(c.part == "fact", c.attribute.is_(None)),
                       sa.and_(c.part == "situation", c.sort.is_(None))),
                c.exposure != "operator", visible_to_reads(CLAIM),
            ).order_by(c.asserted_at.desc(), c.id).limit(limit))).all()
        return tuple(ClaimToRevise(
            row.unit, row.id, row.part, _content_text(row.content),
            (row.exposure, rooms, frozenset(row.identities)), row.told, row.valid_to,
            row.origin_room, rooms,
        ) for row in rows
            for rooms in (rooms_of(row._mapping),))

    async def fill(self, unit: str, looked_at: Mapping[str, ClaimParts]) -> int:
        c = CLAIM.c
        filled = 0
        async with self._engine.begin() as conn:
            await lock_claim_unit(conn, unit)
            for id_, parts in sorted(looked_at.items()):
                # One that was corrected, forgotten or looked at meanwhile is left as it is.
                had = (await conn.execute(sa.select(
                    c.title, c.summary, c.attribute, c.sort,
                ).where(
                    c.unit == unit, c.id == id_, c.state.in_(STANDS),
                    c.parts_checked_at.is_(None), visible_to_reads(CLAIM),
                ).with_for_update())).one_or_none()
                if had is None:
                    continue
                new: dict[str, object] = {
                    name: said for name, held, said in (
                        ("title", had.title, parts.title), ("summary", had.summary, parts.summary),
                        ("sort", had.sort, parts.sort),
                    ) if held is None and said is not None
                }
                if had.attribute is None and parts.attribute is not None:
                    new |= {"attribute": parts.attribute, "value": parts.value}
                await conn.execute(sa.update(CLAIM).where(
                    c.unit == unit, c.id == id_,
                ).values(**new, parts_checked_at=sa.func.now()))
                filled += bool(new)
        return filled
