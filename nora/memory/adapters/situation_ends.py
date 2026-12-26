"""Situations that were given no end: which there are, and one as a revision restates it."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import datetime
from typing import Any
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, INTENTION, REGISTRY
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.memory.adapters.subject_claims import _claim_rooms, _content_text
from nora.memory.domain.admission_proposals import CreateClaim, Link, Revise, Scope
from nora.memory.domain.events import EventPlace, places_from_json
from nora.memory.domain.matters import PLAN
from nora.memory.domain.operator_changes import DATED_PART
from nora.memory.domain.plan_days import HeldPlan
from nora.memory.domain.situation_ends import OpenSituation

_C = CLAIM.c


def _hung_on() -> sa.CTE:
    """Each claim an open intention points at, with the later versions of it."""
    e, i = EDGE.c, INTENTION.c
    hung = sa.select(e.unit, e.dst_id.label("id")).select_from(EDGE.join(
        INTENTION, sa.and_(i.unit == e.unit, i.id == e.src_id),
    )).where(e.state == "live", i.state == "open").cte("hung", recursive=True)
    return hung.union(sa.select(_C.unit, _C.id).select_from(CLAIM.join(
        hung, sa.and_(_C.unit == hung.c.unit, _C.replaces == hung.c.id))))


class SqlOpenSituations:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def without_end(
        self, before: datetime, limit: int,
    ) -> tuple[Sequence[OpenSituation], int]:
        hung = _hung_on()
        told = sa.func.coalesce(_C.occurred_at, _C.asserted_at)
        held = sa.exists().where(hung.c.unit == _C.unit, hung.c.id == _C.id)
        open_ones = (
            _C.part == DATED_PART, _C.state == "live", _C.valid_to.is_(None),
            _C.exposure != "operator", told < before, visible_to_reads(CLAIM),
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(sa.select(
                _C.unit, _C.id, _C.content, _C.exposure, _C.origin_room, _C.lineage,
                _C.identities, _C.valid_from, told.label("told_at"),
            ).where(*open_ones, ~held).order_by(told, _C.id).limit(limit))).all()
            left = await conn.scalar(
                sa.select(sa.func.count()).select_from(CLAIM).where(*open_ones, held))
        return tuple(OpenSituation(
            row.unit, row.id, _content_text(row.content), row.told_at, row.valid_from,
            (row.exposure, frozenset(_claim_rooms(row.origin_room, row.lineage)),
             frozenset(row.identities)),
        ) for row in rows), left or 0

    async def plans_without_day(self, now: datetime, limit: int) -> Sequence[HeldPlan]:
        told = sa.func.coalesce(_C.occurred_at, _C.asserted_at)
        async with self._engine.connect() as conn:
            rows = (await conn.execute(sa.select(
                _C.unit, _C.id, _C.content, _C.exposure, _C.origin_room, _C.lineage,
                _C.identities, _C.valid_to, told.label("told_at"),
            ).where(
                _C.part == DATED_PART, _C.state == "live", _C.sort == PLAN,
                _C.valid_from.is_(None), sa.or_(_C.valid_to.is_(None), _C.valid_to > now),
                _C.exposure != "operator", visible_to_reads(CLAIM),
            ).order_by(told, _C.id).limit(limit))).all()
        return tuple(HeldPlan(
            row.unit, row.id, _content_text(row.content), row.told_at, row.valid_to,
            (row.exposure, frozenset(_claim_rooms(row.origin_room, row.lineage)),
             frozenset(row.identities)),
        ) for row in rows)

    async def stored(self, ids: Collection[str]) -> frozenset[str]:
        """Which of these changes were written, whatever became of them."""
        r = REGISTRY.c
        async with self._engine.connect() as conn:
            return frozenset(await conn.scalars(sa.select(r.id).where(r.id.in_(ids))))

    async def dated(
        self, unit: str, claim_id: str, valid_to: datetime | None,
    ) -> tuple[Revise, tuple[str, ...]] | None:
        """The situation said again with this end, or without one, and the rows it names. None
        when it is no longer as it was looked at. Everything else about it stays as it is."""
        hung = _hung_on()
        return await self._said_again(unit, claim_id, (
            _C.valid_to.is_(None), ~sa.exists().where(
                hung.c.unit == _C.unit, hung.c.id == _C.id),
        ) if valid_to is not None else (_C.valid_to.is_not(None),), valid_to=valid_to)

    async def on_day(
        self, unit: str, claim_id: str, valid_from: datetime | None, valid_to: datetime | None,
        part_of_day: str | None,
    ) -> tuple[Revise, tuple[str, ...]] | None:
        """The plan said again with this day, or without one, as `dated` does with an end."""
        return await self._said_again(
            unit, claim_id, (_C.sort == PLAN, _C.valid_from.is_(None) if valid_from is not None
                             else _C.valid_from.is_not(None)),
            valid_from=valid_from, valid_to=valid_to, part_of_day=part_of_day)

    async def placed(
        self, unit: str, claim_id: str, valid_from: datetime | None, valid_to: datetime | None,
        part_of_day: str | None, places: tuple[EventPlace, ...],
    ) -> tuple[Revise, tuple[str, ...]] | None:
        """The plan said again with these places at this time, or without a place, as `dated` does
        with an end."""
        return await self._said_again(
            unit, claim_id, (_C.sort == PLAN, _C.places.is_(None) if places
                             else _C.places.is_not(None)),
            valid_from=valid_from, valid_to=valid_to, part_of_day=part_of_day, places=places)

    async def _said_again(
        self, unit: str, claim_id: str, as_looked_at: tuple[sa.ColumnElement[bool], ...],
        **said: Any,
    ) -> tuple[Revise, tuple[str, ...]] | None:
        e = EDGE.c
        async with self._engine.connect() as conn:
            row = (await conn.execute(sa.select(CLAIM).where(
                _C.unit == unit, _C.id == claim_id, _C.part == DATED_PART, _C.state == "live",
                visible_to_reads(CLAIM), *as_looked_at,
            ))).mappings().one_or_none()
            if row is None:
                return None
            links = (await conn.execute(sa.select(
                e.type, e.dst_id, e.basis, e.reasoning, e.confidence,
            ).where(
                e.unit == unit, e.src_id == claim_id, e.state == "live",
                # What it is about is carried over by the revision itself.
                e.type != "about", visible_to_reads(EDGE),
            ).order_by(e.id))).all()
        new = f"claim:{uuid4().hex}"
        replacement = CreateClaim(
            id=new, basis="inferred", scope=Scope(unit, exposure=None),
            reasoning=row["reasoning"], confidence=row["confidence"],
            citations=tuple(link.dst_id for link in links if link.type == "cites"),
            links=tuple(Link(
                type=link.type, source=new, target=link.dst_id, basis=link.basis,
                reasoning=link.reasoning, confidence=link.confidence,
            ) for link in links if link.type != "cites"),
            part=DATED_PART, content=row["content"], title=row["title"], summary=row["summary"],
            sort=row["sort"], told_at=row["occurred_at"] or row["asserted_at"],
            **{"valid_from": row["valid_from"], "valid_to": row["valid_to"],
               "part_of_day": row["part_of_day"], "places": places_from_json(row["places"]),
               "due": row["due"], "owed_by": row["owed_by"], "owed_to": row["owed_to"],
               **said},
        )
        return (Revise(base=claim_id, replacement=replacement),
                (claim_id, *dict.fromkeys(link.dst_id for link in links)))
