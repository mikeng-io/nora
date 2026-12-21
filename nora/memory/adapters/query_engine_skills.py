"""Find a unit's live learned skills on a graph read's snapshot, before its audience scopes them."""

from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.memory.domain.skill_admission import SKILL_PART, SkillContent, skill_content

LiveSkill = tuple[str, SkillContent, tuple[str, ...]]


async def any_live_skill(conn: AsyncConnection, unit: str) -> bool:
    """Whether the unit holds a live learned skill at all, before an audience read is opened."""
    c = CLAIM.c
    return bool(await conn.scalar(sa.select(sa.exists().where(
        c.unit == unit, c.part == SKILL_PART, c.state == "live", visible_to_reads(CLAIM),
    ))))


async def live_skills(
    conn: AsyncConnection, unit: str, now: datetime, limit: int, name: str | None = None,
) -> list[LiveSkill]:
    """Live skill heads, newest first, at most `limit` and only `name` when given, each with
    every row cited along its revisions."""
    c = CLAIM.c
    heads = sa.select(c.id, c.content).where(
        c.unit == unit, c.part == SKILL_PART, c.state == "live",
        sa.or_(c.valid_to.is_(None), c.valid_to > now), c.exposure != "operator",
        visible_to_reads(CLAIM),
        *((c.content["name"].astext == name,) if name is not None else ()),
    ).order_by(c.asserted_at.desc(), c.id).limit(limit)
    found = (await conn.execute(heads)).all()
    ids = [row.id for row in found]
    if not ids:
        return []
    older = CLAIM.alias("older")
    chain = sa.select(c.id.label("head"), c.id.label("member"), c.replaces).where(
        c.unit == unit, c.id.in_(ids),
    ).cte("skill_chain", recursive=True)
    chain = chain.union_all(sa.select(chain.c.head, older.c.id, older.c.replaces).where(
        older.c.unit == unit, older.c.id == chain.c.replaces,
    ))
    cited: dict[str, list[str]] = {}
    for head, target in await conn.execute(
        sa.select(chain.c.head, EDGE.c.dst_id).join(EDGE, sa.and_(
            EDGE.c.unit == unit, EDGE.c.src_id == chain.c.member,
            EDGE.c.type == "cites", EDGE.c.state == "live",
        )).order_by(EDGE.c.dst_id),
    ):
        cited.setdefault(head, []).append(target)
    return [
        (row.id, content, tuple(dict.fromkeys(cited.get(row.id, ()))))
        for row in found if (content := skill_content(row.content)) is not None
    ]
