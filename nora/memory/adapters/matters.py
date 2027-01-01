"""The open matters of a unit: which there are, and which of them end on one day."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, cast
from uuid import uuid4
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.clearance import Clearance
from nora.domain.lineage import split_room
from nora.domain.time_text import ZONE
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.infra.sql.engine import sql_clock
from nora.memory.adapters.query_engine_ranges import (
    listed,
    matter_at,
    recorded_room_kinds,
    ties,
)
from nora.memory.adapters.query_engine_readable import of_table, perhaps_readable
from nora.memory.adapters.subject_claims import _content_text
from nora.memory.app.matters import SAID_CHARS, MatterToJoin
from nora.memory.domain.admission_ports import NewMatter
from nora.memory.domain.admission_proposals import AddEdge, Retire, Scope
from nora.memory.domain.matters import MATTERS, PLAN, Named, last_day, named, sounds_alike, worn
from nora.memory.domain.operator_changes import DATED_PART, HANGS_BY
from nora.memory.domain.row_sources import rooms_of

#: How many open matters a reflection pass is told of by name.
MATTERS_SHOWN = 80
#: So much of a note stands for its name where it has none.
NAME_CHARS = 80
#: So much of a matter's note is told beside its name, where it has no summary.
SUMMARY_CHARS = 160
_C = CLAIM.c


def _open(at: datetime, tied: sa.CTE) -> tuple[sa.ColumnElement[bool], ...]:
    return (_C.part == DATED_PART, _C.state == "live", _C.asserted_at <= at,
            sa.or_(_C.valid_to.is_(None), _C.valid_to > at), matter_at(_C, at, tied))


def _named(title: str | None, summary: str | None, text: str) -> Named:
    return named(title or text[:NAME_CHARS], f"{summary or ''} {text[:SAID_CHARS]}")


def _hangs(at: datetime) -> sa.ColumnElement[bool]:
    e, under = EDGE.c, CLAIM.alias("under")
    main = under.c
    return sa.exists(sa.select(1).select_from(EDGE.join(
        under, sa.and_(main.unit == e.unit, main.id == e.dst_id),
    )).where(e.unit == _C.unit, e.src_id == _C.id, e.type == HANGS_BY, e.state == "live",
             # A link stays with the version of the matter that it was made to.
             main.part == DATED_PART, main.state.in_(("live", "superseded")),
             sa.or_(main.valid_to.is_(None), main.valid_to > at)))


def _goes_on(unit: str, going: tuple[sa.ColumnElement[bool], ...]) -> sa.CTE:
    # A link stays with the version it was made to, so each is told by the id of every version.
    older = CLAIM.alias("older")
    first = sa.select(_C.id, _C.replaces).where(
        *going, visible_to_reads(CLAIM)).cte("goes_on", recursive=True)
    return first.union(sa.select(older.c.id, older.c.replaces).select_from(older.join(
        first, sa.and_(older.c.unit == unit, older.c.id == first.c.replaces))))


async def _parts(conn: AsyncConnection, unit: str) -> Mapping[str, int]:
    """How many open matters hang under each, whichever version of it they were hung under."""
    e, part, later = EDGE.c, CLAIM.alias("part"), CLAIM.alias("later")
    hung = sa.select(e.src_id.label("part"), e.dst_id.label("id")).select_from(EDGE.join(
        part, sa.and_(part.c.unit == e.unit, part.c.id == e.src_id),
    )).where(e.unit == unit, e.type == HANGS_BY, e.state == "live", part.c.state == "live",
             part.c.part == DATED_PART, part.c.sort.in_(MATTERS),
             ).cte("hung", recursive=True)
    hung = hung.union(sa.select(hung.c.part, later.c.id).select_from(later.join(
        hung, sa.and_(later.c.unit == unit, later.c.replaces == hung.c.id))))
    rows = await conn.execute(sa.select(
        hung.c.id, sa.func.count(hung.c.part.distinct()).label("count")).group_by(hung.c.id))
    return {row.id: row.count for row in rows}


@dataclass(frozen=True, slots=True)
class OpenMatter:
    id: str
    sort: str | None
    title: str | None
    summary: str | None
    text: str
    valid_to: datetime | None
    origin_room: str | None
    valid_from: datetime | None = None
    due: date | None = None


def open_matters(
    unit: str, at: datetime, clearance: Clearance | None = None,
) -> sa.Select[Any]:
    """Those that go on and hang under no other that does: the ones that end first, and then
    those without an end or a day they are due, the newest first."""
    e, tied = EDGE.c, ties(unit, at)
    going = *perhaps_readable(CLAIM, unit, clearance), *_open(at, tied), listed(_C, at, tied)
    goes_on = _goes_on(unit, going)
    inside = sa.exists().where(e.unit == unit, e.src_id == _C.id, e.type == HANGS_BY,
                               e.state == "live", e.dst_id == goes_on.c.id)
    # A part the reviser gave later than `at` is not told of in a read of that moment.
    known = sa.or_(_C.parts_checked_at.is_(None), _C.parts_checked_at <= at)
    return sa.select(
        _C.id, _C.sort, sa.case((known, _C.title)).label("title"),
        sa.case((known, _C.summary)).label("summary"), _C.content, _C.valid_to,
        _C.origin_room, _C.valid_from, _C.due, of_table(CLAIM),
    ).where(*going, ~inside).order_by(
        sa.func.coalesce(_C.valid_to, _C.due).asc().nulls_last(), _C.asserted_at.desc(), _C.id)


def matter_of(row: Any) -> OpenMatter:
    return OpenMatter(row.id, row.sort, row.title, row.summary, _content_text(row.content),
                      row.valid_to, row.origin_room, row.valid_from, row.due)


async def matters_like(
    conn: AsyncConnection, unit: str, at: datetime | None, matter: NewMatter,
) -> tuple[str, ...]:
    """The open matters of a unit that may be the same as a new one: the plans that end on its
    day, and then those that sound like it where not both have an end. As of `at`, or of the
    read's own now."""
    at = at or sql_clock(conn, None) or cast(
        "datetime", await conn.scalar(sa.select(sa.func.now())))
    day = last_day(matter.valid_to, ZoneInfo(ZONE)) if matter.valid_to else None
    held = (_C.unit == unit, _C.part == DATED_PART, _C.state == "live",
            _C.exposure != "operator", _C.asserted_at <= at, visible_to_reads(CLAIM))
    # What is said of a day after it is over still belongs to what was planned for it.
    on_that_day = () if day is None or matter.sort != PLAN else (await conn.scalars(
        sa.select(_C.id).where(
            *held, sa.or_(_C.sort == PLAN, _C.sort.is_(None)),
            _C.valid_to > day[0], _C.valid_to <= day[1]).order_by(_C.id))).all()
    rows = (await conn.execute(sa.select(
        _C.id, _C.title, _C.summary, _C.content, _C.valid_to, _hangs(at).label("hangs"),
    # One that nobody spoke of for long is no longer shown, but a new word takes it up again.
    ).where(*held, matter_at(_C, at, ties(unit, at)),
            sa.or_(_C.valid_to.is_(None), _C.valid_to > at),
            ).order_by(_C.id))).all()
    words = {row.id: _named(row.title, row.summary, _content_text(row.content)) for row in rows}
    common = worn([words[row.id] for row in rows if not row.hangs])
    mine = _named(matter.name, None, matter.says)
    alike = [row.id for row in rows if not (day and row.valid_to)
             and sounds_alike(mine, words[row.id], common)]
    return (*on_that_day, *alike)


class SqlMattersToJoin:
    """The open matters that hang under no other, and the links that hang one under another."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def standing_alone(self, at: datetime) -> Mapping[str, Sequence[MatterToJoin]]:
        """By unit, in the order they end."""
        found: dict[str, list[MatterToJoin]] = {}
        async with self._engine.connect() as conn:
            for unit in await conn.scalars(sa.select(_C.unit).where(
                    _C.part == DATED_PART, _C.state == "live").distinct().order_by(_C.unit)):
                rows = (await conn.execute(sa.select(
                    _C.id, _C.sort, _C.title, _C.summary, _C.content, _C.valid_to,
                    _C.identities, _C.origin_room, _C.lineage,
                ).where(
                    _C.unit == unit, _C.exposure != "operator", visible_to_reads(CLAIM),
                    *_open(at, ties(unit, at)), ~_hangs(at),
                ).order_by(
                    _C.valid_to.asc().nulls_last(), _C.asserted_at.desc(), _C.id))).all()
                rooms = {row.id: rooms_of(row._mapping) for row in rows}
                parts = await _parts(conn, unit)
                direct = await _direct(conn, {room for held in rooms.values() for room in held})
                found[unit] = [MatterToJoin(
                    row.id, row.sort, row.title,
                    " ".join(filter(None, (row.summary, _content_text(row.content)))),
                    row.valid_to, frozenset(row.identities),
                    rooms[row.id], direct.intersection(rooms[row.id]),
                    parts.get(row.id, 0),
                ) for row in rows]
        return found

    async def still_hung(self, unit: str, links: Collection[str]) -> Mapping[str, Sequence[str]]:
        """By each of these links, the live ones that say it now: itself, or the one that a later
        version of the part took over."""
        first, now, later = EDGE.alias("first").c, EDGE.alias("now").c, CLAIM.alias("later").c
        part = sa.select(first.id.label("link"), first.src_id.label("id"), first.dst_id).where(
            first.unit == unit, first.id.in_(links)).cte("part", recursive=True)
        part = part.union(sa.select(part.c.link, later.id, part.c.dst_id).where(
            later.unit == unit, later.replaces == part.c.id))
        found: dict[str, list[str]] = {}
        async with self._engine.connect() as conn:
            for row in await conn.execute(sa.select(part.c.link, now.id).where(
                now.unit == unit, now.src_id == part.c.id, now.dst_id == part.c.dst_id,
                now.type == HANGS_BY, now.state == "live").order_by(now.id)):
                found.setdefault(row.link, []).append(row.id)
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
