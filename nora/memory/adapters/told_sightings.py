"""A sighting its own person told: that a picture shows them. It is written on the transaction in
which media keeps the face, under the person's lock and then the unit's claim lock."""

from __future__ import annotations

from collections.abc import Callable, Mapping

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.changes import media_changed
from nora.domain.sightings import Sighting
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.gallery_notices import tell_media
from nora.infra.sql.graph_revocations import lock_claim_unit
from nora.infra.sql.schema import SOCIAL_ITEM
from nora.memory.adapters.admission_rows import SqlAdmissionRows
from nora.memory.adapters.write_engine import SqlGraphWriteEngine
from nora.memory.domain.admission import Refusal, decide_admission
from nora.memory.domain.admission_proposals import ResolvedReferences
from nora.memory.domain.sightings import SIGHTING_PART, recognition_context, sighting_claim
from nora.memory.domain.write_engine import WriteContext

_C, _E = CLAIM.c, EDGE.c


def _standing_in(unit: str, item: str) -> sa.Select[tuple[str, list[str], str]]:
    return sa.select(_C.id, _C.identities, _C.state).join_from(CLAIM, EDGE, sa.and_(
        _E.unit == _C.unit, _E.src_id == _C.id, _E.type == "cites",
    )).where(_C.unit == unit, _C.part == SIGHTING_PART, _E.dst_id == item,
             _C.state.in_(("live", "awaiting_weighing")))


class SqlToldSightings:
    """Memory's part of *that's me*: media holds the person's lock and asks whether they may be
    named, and this admits the claim as recognition's own are."""

    def __init__(
        self, engine: AsyncEngine, rows: SqlAdmissionRows, writes: SqlGraphWriteEngine,
        revisions: Callable[[], Mapping[str, str | None]],
    ) -> None:
        self._engine = engine
        self._rows = rows
        self._writes = writes
        self._revisions = revisions

    async def hold(self, conn: AsyncConnection, unit: str) -> None:
        """Let nobody dispute or forget a claim of the unit until the caller commits."""
        await lock_claim_unit(conn, unit)

    async def others(self, unit: str, item: str, person_ids: tuple[str, ...]) -> frozenset[str]:
        """The standing sightings of anybody else in the item."""
        async with self._engine.connect() as conn:
            rows = (await conn.execute(_standing_in(unit, item))).all()
        return frozenset(r.id for r in rows if not set(person_ids) & set(r.identities))

    async def tell(
        self, conn: AsyncConnection, *, unit: str, item: str, person_ids: tuple[str, ...],
        picture: str, others: frozenset[str],
    ) -> bool:
        """Name the person in the item as told by them, in place of any sighting of theirs. False,
        with nothing written, when `others` are not who else is named now or the item is gone."""
        await lock_claim_unit(conn, unit)
        standing = (await conn.execute(_standing_in(unit, item))).all()
        own = [r for r in standing if set(person_ids) & set(r.identities)]
        if {r.id for r in standing} - {r.id for r in own} != others:
            return False
        [person, *_] = person_ids
        # The time now, under the locks: a dispute that went before must not look later.
        context = recognition_context(
            unit, self._revisions(), at=await conn.scalar(sa.select(sa.func.clock_timestamp())))
        decided = decide_admission(
            sighting_claim(unit, Sighting(item, person, picture, ""), told=True), context, (item,),
            await self._rows.on(conn, unit, item), ResolvedReferences({}, {person: person}))
        if isinstance(decided, Refusal):
            return False
        await conn.execute(sa.update(CLAIM).where(
            _C.unit == unit, _C.id.in_([r.id for r in own])).values(state="hidden"))
        # The `about` edge every claim carries needs the person's own pointer entity.
        await SqlCognitiveGraph.identity_pointer_in(conn, unit, person)
        # `within` media's transaction, which holds the person's lock and asked who may be named.
        await self._writes.persist_admitted_proposal(
            decided, WriteContext.of_pass(context, (item,)), within=conn)
        # Said only of a new name: that a known one was confirmed is nobody else's to hear.
        if all(r.state != "live" for r in own):
            await tell_media(
                conn, media_changed, SOCIAL_ITEM.c.unit == unit, SOCIAL_ITEM.c.graph_id == item)
        return True
