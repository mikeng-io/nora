"""Answer the skill catalogue from the graph: a unit's live learned skills, where their evidence
may show.

A skill is listed in a room only when the room's audience may read the skill row and every row it
was induced from, through any revision: the same audience read every graph row takes, so a skill
grounded in a direct room stays there. A read that cannot settle that raises, and the catalogue
lists no learned skill rather than one it could not check.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.learned_skills import LearnedSkill, SkillScope
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.memory.adapters.query_engine import SqlGraphQueryEngine
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.app.act_scope import graph_handles, seed_pass_shown
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime
from nora.memory.domain.retrieval import ReadingRoom, RetrievalUnavailableError
from nora.memory.domain.skill_admission import SKILL_PART, SkillContent, skill_content

_BUDGET = GraphReadBudget(512, 512, 1, 512, 512, 10)
#: How many live skills one unit may hold beyond the listing cap while scope filters them.
_READ_MARGIN = 4


class SqlLearnedSkills:
    def __init__(
        self, engine: AsyncEngine, reads: SqlGraphQueryEngine,
        *, clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._engine = engine
        self._reads = reads
        self._clock = clock

    async def available(self, scope: SkillScope, *, limit: int) -> Sequence[LearnedSkill]:
        found = await self._scoped(scope, limit * _READ_MARGIN, None, limit)
        return [skill for _, skill in found]

    async def load(self, scope: SkillScope, name: str) -> LearnedSkill | None:
        """The named skill, re-read and re-scoped now; loading it shows the pass its row, so a
        decision can rest on it."""
        found = await self._scoped(scope, 1, name, 1)
        if not found:
            return None
        graph_id, skill = found[0]
        seed_pass_shown((graph_id,))
        handle = graph_handles({graph_id}).get(graph_id, graph_id)
        return LearnedSkill(skill.name, skill.description, skill.instructions, skill.tools,
                            ref=handle)

    async def _scoped(
        self, scope: SkillScope, read: int, name: str | None, limit: int,
    ) -> list[tuple[str, LearnedSkill]]:
        """Read live skills and their scope in one snapshot, in batches within the read budget."""
        if not await self._any_live(scope.unit):
            return []  # most units hold none: no audience read for them
        room = ReadingRoom(scope.platform, scope.conversation_id, expected_unit=scope.unit)
        found: list[tuple[str, LearnedSkill]] = []
        async with self._reads.open_audience(
            room, frozenset(), GraphReadTime(self._clock()), _BUDGET,
        ) as session:
            batch: list[tuple[str, SkillContent, tuple[str, ...]]] = []
            size = 0
            # The same snapshot as the scope read, as the package's retrieval reads do.
            for row in await self._live(session._conn, scope.unit, read, name):
                keys = len(row[2]) + 1
                if keys > _BUDGET.rows:
                    continue  # too much to check in one read; listed nowhere rather than unchecked
                if size + keys > _BUDGET.rows:
                    found.extend(await _in_scope(session, batch))
                    if len(found) >= limit:
                        return found[:limit]
                    batch, size = [], 0
                batch.append(row)
                size += keys
            found.extend(await _in_scope(session, batch))
        return found[:limit]

    async def _any_live(self, unit: str) -> bool:
        c = CLAIM.c
        async with self._engine.connect() as conn:
            return bool(await conn.scalar(sa.select(sa.exists().where(
                c.unit == unit, c.part == SKILL_PART, c.state == "live", visible_to_reads(CLAIM),
            ))))

    async def _live(
        self, conn: AsyncConnection, unit: str, limit: int, name: str | None,
    ) -> list[tuple[str, SkillContent, tuple[str, ...]]]:
        """Live skill heads, newest first, each with every row cited along its revisions."""
        c = CLAIM.c
        now = self._clock()
        heads = sa.select(c.id, c.content).where(
            c.unit == unit, c.part == SKILL_PART, c.state == "live",
            sa.or_(c.valid_to.is_(None), c.valid_to > now), c.exposure != "operator",
            visible_to_reads(CLAIM),
            *((c.content["name"].astext == name,) if name is not None else ()),
        ).order_by(c.asserted_at.desc(), c.id).limit(limit)
        older = CLAIM.alias("older")
        found = (await conn.execute(heads)).all()
        ids = [row.id for row in found]
        if not ids:
            return []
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


async def _in_scope(
    session: SqlGraphRead, rows: list[tuple[str, SkillContent, tuple[str, ...]]],
) -> list[tuple[str, LearnedSkill]]:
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
        (id_, LearnedSkill(skill.name, skill.when_to_load, skill.body, skill.tools))
        for id_, skill, cited in rows
        if (head := present.get(id_)) is not None and head.state == "live"
        and session.shows_origin(head.origin_room)
        and cited and all(key in present for key in cited)
    ]
