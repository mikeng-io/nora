"""The lessons and learned skills of a unit, read for the operator from the graph."""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, LESSON_TALLY
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.memory.domain.lessons import HeldLesson, LessonState, Retirement, retirement_id
from nora.memory.domain.skill_admission import LEARNED_PARTS


class SqlLessons:
    """`Lessons` in Postgres."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def lessons(
        self, units: Collection[str], *, state: LessonState | None = None, id_: str | None = None,
        before: tuple[datetime, str] | None = None, limit: int | None = None,
    ) -> tuple[HeldLesson, ...]:
        c, t, e = CLAIM.c, LESSON_TALLY.c, EDGE.c
        states = {
            "live": sa.and_(
                c.state == "live", sa.or_(c.valid_to.is_(None), c.valid_to > sa.func.now())),
            "retired": c.state == "retired"}
        # The row that retires one was never counted or grounded itself.
        evidence = sa.case((c.state == "retired", c.replaces), else_=c.id)
        rows = sa.select(
            c.id, c.unit, c.state, c.part, c.content, c.asserted_at, t.support, t.contradiction,
            evidence.label("evidence"),
        ).select_from(CLAIM.outerjoin(LESSON_TALLY, sa.and_(
            t.unit == c.unit, t.claim_id == evidence, visible_to_reads(LESSON_TALLY),
        ))).where(
            c.unit.in_(units), c.part.in_(LEARNED_PARTS), visible_to_reads(CLAIM),
            sa.or_(*states.values()) if state is None else states[state],
        ).order_by(c.asserted_at.desc(), c.id).limit(limit)
        if id_ is not None:
            rows = rows.where(c.id == id_)
        if before is not None:
            at, last = before
            rows = rows.where(sa.or_(
                c.asserted_at < at, sa.and_(c.asserted_at == at, c.id > last)))
        async with self._engine.connect() as conn:
            # A tally moves with what it counts: both are read at one moment.
            await conn.execution_options(isolation_level="REPEATABLE READ")
            found = (await conn.execute(rows)).all()
            cited = await conn.execute(sa.select(e.unit, e.src_id, e.dst_id).where(
                sa.tuple_(e.unit, e.src_id).in_([(row.unit, row.evidence) for row in found]),
                e.type == "cites", e.state == "live", visible_to_reads(EDGE),
            ).order_by(e.dst_id))
            cites: dict[tuple[str, str], list[str]] = {}
            for unit, source, target in cited:
                cites.setdefault((unit, source), []).append(target)
        return tuple(HeldLesson(
            id=row.id, unit=row.unit, kind=row.part, state=row.state, content=row.content,
            written_at=row.asserted_at, support=row.support, contradiction=row.contradiction,
            cites=tuple(cites.get((row.unit, row.evidence), ()))) for row in found)

    async def retirement(self, operation: UUID) -> Retirement | None:
        c = CLAIM.c
        async with self._engine.connect() as conn:
            row = (await conn.execute(sa.select(c.unit, c.replaces, c.asserted_at).where(
                c.id == retirement_id(operation), c.state == "retired",
                c.occasion == "operator", c.part.in_(LEARNED_PARTS), visible_to_reads(CLAIM),
            ))).one_or_none()
        return None if row is None else Retirement(row.unit, row.replaces, row.asserted_at)
