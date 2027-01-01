"""Indexed target discovery for the mechanical review reader."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.cognitive_graph_schema import CLAIM, INTENTION_VERDICT, LESSON_TALLY
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.memory.adapters.query_engine_readable import of_rooms, of_table, perhaps_readable
from nora.memory.adapters.review_grades import current_grade, lesson_verdict_ids
from nora.memory.domain.pass_inputs import ReviewTarget
from nora.memory.domain.skill_admission import LEARNED_PARTS

if TYPE_CHECKING:
    from nora.memory.adapters.query_engine_session import SqlGraphRead

_STATES = ("live", "awaiting_weighing")


def _due(unit: str, now: datetime) -> sa.Select:
    c = CLAIM.c
    return sa.select(c.id, c.asserted_at, c.origin_room, c.part).where(
        c.unit == unit,
        c.part == sa.literal_column("'guess'"),
        c.state.in_((sa.literal_column("'live'"), sa.literal_column("'awaiting_weighing'"))),
        c.window_end <= now,
        ~current_grade(unit, c.id),
    )


def due_guesses(unit: str, now: datetime) -> sa.Select:
    """All of the unit, for the work of waking and pruning alone: nobody is shown one."""
    return _due(unit, now).where(CLAIM.c.exposure != "operator", visible_to_reads(CLAIM))


def _due_lessons(unit: str) -> sa.Select:
    t, c = LESSON_TALLY.c, CLAIM.c
    return (
        sa.select(t.claim_id, t.asserted_at, c.origin_room, c.part)
        .join(
            CLAIM,
            sa.and_(c.unit == t.unit, c.id == t.claim_id),
        )
        .where(
            t.unit == unit,
            t.contradiction > 0,
            c.part.in_(LEARNED_PARTS),
            c.state.in_(_STATES),
            t.exposure != "operator",
            c.exposure != "operator",
            visible_to_reads(LESSON_TALLY),
            visible_to_reads(CLAIM),
            ~current_grade(unit, t.claim_id, newer_than=t.asserted_at),
        )
    )


async def _guess_pages(
    conn: AsyncConnection,
    unit: str,
    now: datetime,
    size: int,
) -> AsyncIterator[tuple[ReviewTarget, ...]]:
    c = CLAIM.c
    statement = due_guesses(unit, now).add_columns(c.window_end).order_by(c.window_end, c.id)
    after = None
    while True:
        seek = (
            statement
            if after is None
            else statement.where(
                sa.tuple_(c.window_end, c.id) > after,
            )
        )
        rows = (await conn.execute(seek.limit(size))).all()
        if rows:
            yield tuple(ReviewTarget(*row[:4]) for row in rows)
        if len(rows) < size:
            return
        after = rows[-1].window_end, rows[-1].id


async def _lesson_pages(
    conn: AsyncConnection,
    unit: str,
    size: int,
) -> AsyncIterator[tuple[ReviewTarget, ...]]:
    key = LESSON_TALLY.c.claim_id
    statement = _due_lessons(unit).order_by(key)
    after = None
    while True:
        seek = statement if after is None else statement.where(key > after)
        rows = (await conn.execute(seek.limit(size))).all()
        if rows:
            yield tuple(ReviewTarget(*row) for row in rows)
        if len(rows) < size:
            return
        after = rows[-1].claim_id


async def review_pages(
    conn: AsyncConnection,
    unit: str,
    now: datetime,
    size: int,
) -> AsyncIterator[tuple[ReviewTarget, ...]]:
    async for page in _guess_pages(conn, unit, now, size):
        yield page
    async for page in _lesson_pages(conn, unit, size):
        yield page


def audience_guesses(
    read: SqlGraphRead, now: datetime, aliases: tuple[str, ...], eligible: tuple[str, ...] | None,
) -> sa.Select[Any]:
    """The guesses of these rooms that are due, and of none when the unit is thought over."""
    c, whole_unit = CLAIM.c, read._audience is not None and read._audience.scope.whole_unit
    found = _due(read.unit, now).with_only_columns(c.id, of_table(CLAIM)).where(
        *perhaps_readable(CLAIM, read.unit, read._clearance),
        of_rooms(CLAIM, aliases, whole_unit)).order_by(c.id)
    return found if eligible is None else found.where(c.id.in_(eligible))


def lesson_evidence(read: SqlGraphRead, lesson: str, now: datetime) -> sa.Select[Any]:
    """How often a lesson held, and then its verdicts, those against it first."""
    t, v = LESSON_TALLY.c, INTENTION_VERDICT.c
    found = sa.union_all(
        sa.select(t.graph_id, sa.literal(0).label("place")).where(
            *perhaps_readable(LESSON_TALLY, read.unit, read._clearance), t.claim_id == lesson,
            sa.func.coalesce(t.occurred_at, t.asserted_at) <= now, t.graph_id.is_not(None)),
        sa.select(v.graph_id, sa.case((v.ending == "leaked", 1), else_=2)).where(
            *perhaps_readable(INTENTION_VERDICT, read.unit, read._clearance),
            v.graph_id.in_(lesson_verdict_ids(read.unit, lesson)), v.ended_at <= now),
    ).subquery().c
    return sa.select(found.graph_id).order_by(found.place, found.graph_id)
