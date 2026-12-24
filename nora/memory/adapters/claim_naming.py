"""The claims people may read that have no short name yet, and the write that gives them one."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.cognitive_graph_schema import CLAIM
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.infra.sql.graph_revocations import lock_claim_unit
from nora.memory.adapters.subject_claims import _claim_rooms, _content_text
from nora.memory.app.claim_naming import UnnamedClaim
from nora.memory.domain.claim_label import NAMED_PARTS, ClaimLabel

_STANDS = ("live", "awaiting_weighing")


class SqlUnnamedClaims:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def unnamed(self, limit: int) -> Sequence[UnnamedClaim]:
        """The newest first, for those are what people look at."""
        c = CLAIM.c
        async with self._engine.connect() as conn:
            rows = (await conn.execute(sa.select(
                c.unit, c.id, c.part, c.content, c.exposure, c.origin_room, c.lineage,
                c.identities,
            ).where(
                c.part.in_(NAMED_PARTS), c.state.in_(_STANDS), c.short_name.is_(None),
                c.exposure.in_(("external", "location")), visible_to_reads(CLAIM),
            ).order_by(c.asserted_at.desc(), c.id).limit(limit))).all()
        return tuple(UnnamedClaim(
            row.unit, row.id, row.part, _content_text(row.content),
            (row.exposure, frozenset(_claim_rooms(row.origin_room, row.lineage)),
             frozenset(row.identities)),
        ) for row in rows)

    async def name(self, unit: str, labels: Mapping[str, ClaimLabel]) -> int:
        c = CLAIM.c
        stored = 0
        async with self._engine.begin() as conn:
            await lock_claim_unit(conn, unit)
            for id_, label in sorted(labels.items()):
                # One that was corrected, forgotten or named meanwhile is left as it is.
                done = await conn.execute(sa.update(CLAIM).where(
                    c.unit == unit, c.id == id_, c.state.in_(_STANDS), c.short_name.is_(None),
                ).values(short_name=label.short_name, attribute=label.attribute,
                         value=label.value))
                stored += done.rowcount
        return stored
