"""The plans whose place was not looked up yet, and what was found of each."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import replace

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONPATH
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.cognitive_graph_schema import CLAIM
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.infra.sql.graph_revocations import lock_claim_unit
from nora.infra.sql.item_registration import of_units_on
from nora.memory.adapters.reviser import STANDS
from nora.memory.app.plan_places import PlanToPlace
from nora.memory.domain.events import places_from_json
from nora.memory.domain.matters import PLAN

_TO_LOOK_UP = sa.cast(
    "$[*] ? (exists(@.town) && !exists(@.looked_up) && !exists(@.place))", JSONPATH)


class SqlPlansToPlace:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def to_place(
        self, limit: int, *, besides: Collection[str] = (),
    ) -> Sequence[PlanToPlace]:
        """The next ones first, without `besides`; a plan that is over needs no place on a map."""
        c = CLAIM.c
        async with self._engine.connect() as conn:
            rows = await conn.execute(sa.select(c.unit, c.id, c.places).where(
                of_units_on(self._engine, c.unit),
                c.sort == PLAN, c.state.in_(STANDS), c.places.is_not(None),
                c.id.not_in(besides),
                sa.or_(c.valid_to.is_(None), c.valid_to > sa.func.now()),
                c.exposure != "operator", visible_to_reads(CLAIM),
                sa.func.jsonb_path_exists(c.places, _TO_LOOK_UP),
            ).order_by(c.valid_from.nulls_last(), c.id).limit(limit))
            return tuple(PlanToPlace(row.unit, row.id, places_from_json(row.places))
                         for row in rows)

    async def keep(
        self, unit: str, id_: str,
        found: Mapping[tuple[str, str | None], tuple[float, float] | None],
    ) -> bool:
        """Store what each search gave; False when the plan says none of them any more."""
        c = CLAIM.c
        async with self._engine.begin() as conn:
            await lock_claim_unit(conn, unit)
            held = await conn.scalar(sa.select(c.places).where(
                c.unit == unit, c.id == id_, c.state.in_(STANDS), visible_to_reads(CLAIM),
            ).with_for_update())
            was = places_from_json(held)
            now = tuple(replace(place, looked_up=True, point=found[place.name, place.town])
                        if (place.name, place.town) in found and not place.looked_up else place
                        for place in was)
            if now == was:
                return False
            await conn.execute(sa.update(CLAIM).where(c.unit == unit, c.id == id_).values(
                places=[place.to_json() for place in now]))
            return True
