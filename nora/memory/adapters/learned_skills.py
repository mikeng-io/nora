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

from nora.domain.learned_skills import LearnedSkill, SkillScope
from nora.memory.adapters.query_engine import SqlGraphQueryEngine
from nora.memory.adapters.query_engine_skills import LiveSkill, live_skills
from nora.memory.app.act_scope import graph_handles, seed_pass_shown
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime
from nora.memory.domain.retrieval import ReadingRoom, RetrievalUnavailableError

_BUDGET = GraphReadBudget(512, 512, 1, 512, 512, 10)
#: How many live skills one unit may hold beyond the listing cap while scope filters them.
_READ_MARGIN = 4


class SqlLearnedSkills:
    def __init__(
        self, reads: SqlGraphQueryEngine,
        *, clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._reads = reads
        self._clock = clock

    async def available(self, scope: SkillScope, *, limit: int) -> Sequence[LearnedSkill]:
        rows = await self._in_scope(scope, await self._live(scope.unit, limit * _READ_MARGIN))
        return [skill for _, skill in rows][:limit]

    async def load(self, scope: SkillScope, name: str) -> LearnedSkill | None:
        """The named skill, re-read and re-scoped now; loading it shows the pass its row, so a
        decision can rest on it."""
        live = [row for row in await self._live(scope.unit, None) if row[1].name == name]
        found = await self._in_scope(scope, live[:1])
        if not found:
            return None
        graph_id, skill = found[0]
        seed_pass_shown((graph_id,))
        handle = graph_handles({graph_id}).get(graph_id, graph_id)
        return LearnedSkill(skill.name, skill.description, skill.instructions, skill.tools,
                            ref=handle)

    async def _live(self, unit: str, limit: int | None) -> list[LiveSkill]:
        """Live skill heads, newest first, each with every row cited along its revisions."""
        now = self._clock()
        async with self._reads.open_mechanical(unit, GraphReadTime(now), _BUDGET) as read:
            return await live_skills(read._conn, unit, now, limit)

    async def _in_scope(
        self, scope: SkillScope, rows: list[LiveSkill],
    ) -> list[tuple[str, LearnedSkill]]:
        if not rows:
            return []
        wanted = tuple(dict.fromkeys(key for id_, _, cited in rows for key in (id_, *cited)))
        room = ReadingRoom(scope.platform, scope.conversation_id, expected_unit=scope.unit)
        async with self._reads.open_audience(
            room, frozenset(), GraphReadTime(self._clock()), _BUDGET,
        ) as session:
            result = await session.open_rows(wanted, projection="structure")
        if result.status != "ok":
            raise RetrievalUnavailableError(result.cause or "learned_skills_unread")
        visible = {row.graph_id for row in result.values}
        return [
            (id_, LearnedSkill(skill.name, skill.when_to_load, skill.body, skill.tools))
            for id_, skill, cited in rows
            if cited and {id_, *cited} <= visible
        ]
