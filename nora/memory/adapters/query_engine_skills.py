"""Find a unit's live learned skills on a graph read's snapshot, before its audience scopes them."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.memory.adapters.query_engine_find import find
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.domain.query_engine import GraphRow
from nora.memory.domain.retrieval import RetrievalUnavailableError
from nora.memory.domain.skill_admission import SKILL_PART, SkillContent, skill_content


async def any_live_skill(conn: AsyncConnection, unit: str) -> bool:
    """Whether the unit holds a live learned skill at all, before an audience read is opened."""
    c = CLAIM.c
    return bool(await conn.scalar(sa.select(sa.exists().where(
        c.unit == unit, c.part == SKILL_PART, c.state == "live", visible_to_reads(CLAIM),
    ))))


def live_skills(unit: str, now: datetime, name: str | None = None) -> sa.Select[Any]:
    """Live skill heads, the newest first, and only `name` when given, each with every row cited
    along its revisions; one that cites nothing is none."""
    c, older = CLAIM.c, CLAIM.alias("older")
    chain = sa.select(c.id.label("head"), c.id.label("member"), c.replaces).where(
        c.unit == unit, c.part == SKILL_PART, c.state == "live",
    ).cte("skill_chain", recursive=True)
    chain = chain.union_all(sa.select(chain.c.head, older.c.id, older.c.replaces).where(
        older.c.unit == unit, older.c.id == chain.c.replaces))
    cited = sa.select(
        chain.c.head, sa.func.array_agg(EDGE.c.dst_id.distinct()).label("rests_on"),
    ).join(EDGE, sa.and_(
        EDGE.c.unit == unit, EDGE.c.src_id == chain.c.member, EDGE.c.type == "cites",
        EDGE.c.state == "live"),
    ).group_by(chain.c.head).subquery()
    return sa.select(c.id, cited.c.rests_on, c.content).join(cited, cited.c.head == c.id).where(
        c.unit == unit, sa.or_(c.valid_to.is_(None), c.valid_to > now),
        *((c.content["name"].astext == name,) if name is not None else ()),
    ).order_by(c.asserted_at.desc(), c.id)


async def grounded_skills(
    read: SqlGraphRead, name: str | None, limit: int,
    shows: Callable[[GraphRow], bool] = lambda head: True,
) -> list[tuple[GraphRow, SkillContent, tuple[str, ...]]]:
    """The first `limit` live skills and one more, whose own row and every row cited along its
    revisions may be opened here. A read that fails raises."""
    found = await find(read, live_skills(read.unit, read._time.clock, name), limit,
                       keep=lambda head: head.state == "live" and shows(head))
    if found.cause:
        raise RetrievalUnavailableError(found.cause)
    return [(head, content, tuple(one.rests_on))
            for one, head in zip(found.asked, found.values, strict=True)
            if (content := skill_content(one.content)) is not None]
