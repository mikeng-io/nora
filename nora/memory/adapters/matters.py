"""The open matters of a unit: which there are, and which of them end on one day."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.lineage import split_room
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, INTENTION
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.memory.adapters.query_engine_ranges import recorded_room_kinds
from nora.memory.adapters.subject_claims import _claim_rooms, _content_text
from nora.memory.app.matters import MatterToJoin
from nora.memory.domain.admission_proposals import AddEdge, Retire, Scope
from nora.memory.domain.matters import MATTERS, PLAN
from nora.memory.domain.operator_changes import DATED_PART, HANGS_BY

#: How many open matters a reflection pass is told of by name.
MATTERS_SHOWN = 80
_C = CLAIM.c


def matter_at(claim: Any, at: datetime) -> sa.ColumnElement[bool]:
    """`is_matter` in SQL, for a claim's columns."""
    e, i = EDGE.alias("held_edge"), INTENTION.alias("held_by")
    held = sa.exists(sa.select(1).select_from(e.join(
        i, sa.and_(i.c.unit == e.c.unit, i.c.id == e.c.src_id),
    )).where(
        e.c.unit == claim.unit, e.c.dst_id == claim.id, e.c.type == "rests_on",
        e.c.state == "live", i.c.state == "open",
    ))
    return sa.or_(claim.sort.in_(MATTERS), sa.and_(claim.sort.is_(None), sa.or_(
        claim.valid_from > at, claim.valid_to > at, held)))


def _open(unit: str, at: datetime) -> tuple[sa.ColumnElement[bool], ...]:
    return (_C.unit == unit, _C.part == DATED_PART, _C.state == "live",
            _C.exposure != "operator", sa.or_(_C.valid_to.is_(None), _C.valid_to > at),
            _C.asserted_at <= at, matter_at(_C, at), visible_to_reads(CLAIM))


@dataclass(frozen=True, slots=True)
class OpenMatter:
    id: str
    sort: str | None
    title: str | None
    text: str
    valid_to: datetime | None
    origin_room: str | None


async def open_matters(
    conn: AsyncConnection, unit: str, at: datetime, limit: int,
) -> Sequence[OpenMatter]:
    """Those that end first, and then those without an end, the newest first."""
    # A part the reviser gave later than `at` is not told of in a read of that moment.
    known = sa.or_(_C.parts_checked_at.is_(None), _C.parts_checked_at <= at)
    rows = await conn.execute(sa.select(
        _C.id, _C.sort, sa.case((known, _C.title)).label("title"), _C.content, _C.valid_to,
        _C.origin_room,
    ).where(*_open(unit, at)).order_by(
        _C.valid_to.asc().nulls_last(), _C.asserted_at.desc(), _C.id).limit(limit))
    return tuple(OpenMatter(row.id, row.sort, row.title, _content_text(row.content),
                            row.valid_to, row.origin_room) for row in rows)


async def plans_ending(
    conn: AsyncConnection, unit: str, begins: datetime, ends: datetime,
) -> frozenset[str]:
    """The open plans of a unit that end after `begins` and by `ends`."""
    return frozenset(await conn.scalars(sa.select(_C.id).where(
        _C.unit == unit, _C.part == DATED_PART, _C.state == "live",
        sa.or_(_C.sort == PLAN, _C.sort.is_(None)), _C.exposure != "operator",
        _C.valid_to > begins, _C.valid_to <= ends, visible_to_reads(CLAIM),
    )))


class SqlMattersToJoin:
    """The open matters that hang under no other, and the links that hang one under another."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def standing_alone(self, at: datetime) -> Mapping[str, Sequence[MatterToJoin]]:
        """By unit, in the order they end."""
        e, under = EDGE.c, CLAIM.alias("under")
        main = under.c
        hangs = sa.exists(sa.select(1).select_from(EDGE.join(
            under, sa.and_(main.unit == e.unit, main.id == e.dst_id),
        )).where(e.unit == _C.unit, e.src_id == _C.id, e.type == HANGS_BY, e.state == "live",
                 # A link stays with the version of the matter that it was made to.
                 main.part == DATED_PART, main.state.in_(("live", "superseded"))))
        found: dict[str, list[MatterToJoin]] = {}
        async with self._engine.connect() as conn:
            for unit in await conn.scalars(sa.select(_C.unit).where(
                    _C.part == DATED_PART, _C.state == "live").distinct().order_by(_C.unit)):
                rows = (await conn.execute(sa.select(
                    _C.id, _C.sort, _C.title, _C.summary, _C.content, _C.valid_to,
                    _C.identities, _C.origin_room, _C.lineage,
                ).where(*_open(unit, at), ~hangs).order_by(
                    _C.valid_to.asc().nulls_last(), _C.asserted_at.desc(), _C.id))).all()
                rooms = {row.id: _claim_rooms(row.origin_room, row.lineage) for row in rows}
                direct = await _direct(conn, {room for held in rooms.values() for room in held})
                found[unit] = [MatterToJoin(
                    row.id, row.sort, row.title, row.summary or _content_text(row.content),
                    row.valid_to, frozenset(row.identities),
                    frozenset(rooms[row.id]), direct.intersection(rooms[row.id]),
                ) for row in rows]
        return found


async def _direct(conn: AsyncConnection, rooms: set[str]) -> frozenset[str]:
    parts = {room: split_room(room) for room in rooms}
    kinds = await recorded_room_kinds(conn, tuple(sorted(
        {(platform or "", ref) for platform, ref in parts.values()})))
    return frozenset(room for room, (platform, ref) in parts.items()
                     if "dm" in kinds.get((platform or "", ref), ()))


def hang(unit: str, part: str, main: str) -> AddEdge:
    return AddEdge(
        id=f"edge:{uuid4().hex}", basis="inferred", scope=Scope(unit, exposure=None),
        reasoning="deduced", confidence="medium", type=HANGS_BY, source=part, target=main)


def unhang(unit: str, edge: str) -> Retire:
    return Retire(
        id=f"edge:{uuid4().hex}", basis="inferred", scope=Scope(unit, exposure=None),
        reasoning="deduced", confidence="medium", base=edge, expected_kind="edge")
