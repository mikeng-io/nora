"""Answer the skill catalogue from the graph: a unit's live learned skills, where evidence may show.

A skill is listed in a room only when the room's audience may read the skill row and every row it
was induced from, through any revision, so a skill grounded in a direct room stays there. A read
that cannot settle that raises, and the catalogue lists no learned skill rather than one unchecked.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime

from nora.domain.learned_skills import LearnedSkill, SkillScope
from nora.memory.adapters.query_engine import SqlGraphQueryEngine
from nora.memory.adapters.query_engine_skills import any_live_skill, grounded_skills, live_skills
from nora.memory.app.act_scope import graph_handles, seed_pass_shown
from nora.memory.app.pass_sources import note_sources
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime
from nora.memory.domain.retrieval import ReadingRoom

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
        note_sources(None)  # Its sources were checked above, and are not read out with it.
        handle = graph_handles({graph_id}).get(graph_id, graph_id)
        return LearnedSkill(skill.name, skill.description, skill.instructions, skill.tools,
                            ref=handle)

    async def _scoped(
        self, scope: SkillScope, heads: int, name: str | None, limit: int,
    ) -> list[tuple[str, LearnedSkill]]:
        """Read live skills and their scope in one snapshot, in batches within the read budget."""
        now = self._clock()
        async with self._reads.open_mechanical(scope.unit, GraphReadTime(now), _BUDGET) as probe:
            if not await any_live_skill(probe._conn, scope.unit):
                return []  # most units hold none: no audience read for them
        room = ReadingRoom(
            scope.platform, scope.conversation_id, scope.live, expected_unit=scope.unit)
        async with self._reads.open_audience(
            room, frozenset(), GraphReadTime(now), _BUDGET,
        ) as session:
            # The same snapshot as the scope read, as the package's retrieval reads do.
            rows = await live_skills(session._conn, scope.unit, now, heads, name)
            found = await grounded_skills(
                session, rows, _BUDGET.rows, limit,
                lambda head: session.shows_origin(head.origin_room))
        return [
            (id_, LearnedSkill(skill.name, skill.when_to_load, skill.body, skill.tools))
            for _, (id_, skill, _cited) in found
        ]
