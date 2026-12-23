"""Find a unit's live learned skills on a graph read's snapshot, before its audience scopes them."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.domain.query_engine import GraphRow
from nora.memory.domain.retrieval import RetrievalUnavailableError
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


async def grounded_skills(
    session: SqlGraphRead, rows: list[LiveSkill], size: int, limit: int,
    shows: Callable[[GraphRow], bool],
) -> list[tuple[GraphRow, LiveSkill]]:
    """Of `rows`, at most `limit` whose own row and every row cited along its revisions the
    session may open, read at most `size` rows at a time; one citing more is listed nowhere
    rather than unchecked. A read that fails raises."""
    found: list[tuple[GraphRow, LiveSkill]] = []
    batch: list[LiveSkill] = []
    held = 0
    for row in rows:
        keys = len(row[2]) + 1
        if keys > size:
            continue
        if held + keys > size:
            found.extend(await _grounded(session, batch, shows))
            if len(found) >= limit:
                return found[:limit]
            batch, held = [], 0
        batch.append(row)
        held += keys
    found.extend(await _grounded(session, batch, shows))
    return found[:limit]


async def _grounded(
    session: SqlGraphRead, rows: list[LiveSkill], shows: Callable[[GraphRow], bool],
) -> list[tuple[GraphRow, LiveSkill]]:
    if not rows:
        return []
    wanted = tuple(dict.fromkeys(key for id_, _, cited in rows for key in (id_, *cited)))
    result = await session.open_rows(wanted, projection="structure")
    if result.status != "ok":
        raise RetrievalUnavailableError(result.cause or "learned_skills_unread")
    # A forgotten or deleted row proves nothing about who may read the skill.
    present = {
        row.graph_id: row for row in result.values
        if not row.revoked and not row.deleted_source and row.state != "tombstoned"
    }
    return [
        (head, row) for row in rows
        if (head := present.get(row[0])) is not None and head.state == "live" and shows(head)
        and row[2] and all(key in present for key in row[2])
    ]
