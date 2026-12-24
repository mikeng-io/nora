"""Indexed target discovery for the mechanical review reader."""

from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    GRAPH_EXCHANGE,
    INTENTION_VERDICT,
    LESSON_TALLY,
)
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.infra.sql.mobility import current_build_id
from nora.infra.sql.schema import PRESENCE_STAYS
from nora.infra.sql.source_coverage import epoch_millis
from nora.memory.adapters.review_grades import current_grade, lesson_verdict_ids
from nora.memory.adapters.support_revocation import derived_revoked
from nora.memory.domain.pass_inputs import ReviewTarget
from nora.memory.domain.skill_admission import LEARNED_PARTS

_STATES = ("live", "awaiting_weighing")


def due_guesses(unit: str, now: datetime) -> sa.Select:
    c = CLAIM.c
    return sa.select(c.id, c.asserted_at, c.origin_room, c.part).where(
        c.unit == unit,
        c.part == sa.literal_column("'guess'"),
        c.state.in_((sa.literal_column("'live'"), sa.literal_column("'awaiting_weighing'"))),
        c.window_end <= now,
        c.exposure != "operator",
        visible_to_reads(CLAIM),
        ~current_grade(unit, c.id),
    )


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


async def audience_guess_ids(
    conn: AsyncConnection,
    unit: str,
    now: datetime,
    aliases: tuple[str, ...],
    eligible: tuple[str, ...] | None,
    *,
    include_roomless: bool,
    cap: int,
) -> tuple[str, ...]:
    c = CLAIM.c
    room: sa.ColumnElement[bool] = c.origin_room.in_(aliases)
    if include_roomless:
        room = room | c.origin_room.is_(None)
    candidates = due_guesses(unit, now).with_only_columns(c.id).where(room)
    if eligible is not None:
        candidates = candidates.where(c.id.in_(eligible))
    return tuple(await conn.scalars(candidates.order_by(c.id).limit(cap)))


async def lesson_evidence_ids(
    conn: AsyncConnection,
    unit: str,
    lesson: str,
    now: datetime,
) -> tuple[str, ...]:
    t, v = LESSON_TALLY.c, INTENTION_VERDICT.c
    tally = sa.select(t.graph_id).where(
        t.unit == unit,
        t.claim_id == lesson,
        sa.func.coalesce(t.occurred_at, t.asserted_at) <= now,
        t.graph_id.is_not(None),
    )
    verdicts = (
        sa.select(v.graph_id)
        .where(
            v.unit == unit,
            v.graph_id.in_(lesson_verdict_ids(unit, lesson)),
            v.ended_at <= now,
        )
        .order_by((v.ending != "leaked"), v.graph_id)
        .limit(3)
    )
    return tuple(await conn.scalars(tally.union_all(verdicts)))


async def exchanges_after(
    conn: AsyncConnection,
    unit: str,
    rooms: tuple[tuple[str, str], ...],
    after: datetime,
    until: datetime,
    cap: int,
) -> tuple[sa.Row[Any], ...]:
    """The first exchanges of `rooms` that began after `after`, each room read to `cap`."""
    e = GRAPH_EXCHANGE.c
    paths = [
        sa.select(
            e.graph_id, e.first_ts.label("began"), e.last_ts.label("ended"),
            (e.platform + ":" + e.conversation_id).label("subject"),
        )
        .where(
            e.unit == unit,
            e.platform == platform,
            e.conversation_id == conversation,
            e.state == "live",
            e.first_ts >= epoch_millis(after),
            e.last_ts <= epoch_millis(until),
            ~derived_revoked("graph_exchange"),
        )
        .order_by(e.first_ts, e.first_id)
        .limit(cap)
        for platform, conversation in rooms
    ]
    if not paths:
        return ()
    found = sa.union_all(*(sa.select(path.subquery()) for path in paths)).subquery()
    first = sa.select(found).order_by(found.c.began, found.c.graph_id).limit(cap)
    return tuple(await conn.execute(first))


async def stays_after(
    conn: AsyncConnection,
    unit: str,
    people: tuple[str, ...],
    after: datetime,
    until: datetime,
    cap: int,
) -> tuple[sa.Row[Any], ...]:
    """The first stays of `people` that began after `after`, in the current build."""
    s = PRESENCE_STAYS.c
    statement = (
        sa.select(
            s.graph_id, s.started_ts.label("began"), s.ended_ts.label("ended"),
            s.subject_id.label("subject"),
        )
        .where(
            s.unit == unit,
            s.build_id == current_build_id(),
            s.subject_id.in_(people),
            s.state == "live",
            s.graph_id.is_not(None),
            s.started_ts >= epoch_millis(after),
            s.ended_ts <= epoch_millis(until),
        )
        .order_by(s.started_ts, s.graph_id)
        .limit(cap)
    )
    return tuple(await conn.execute(statement))
