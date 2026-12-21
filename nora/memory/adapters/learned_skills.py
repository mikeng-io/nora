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
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.adapters.query_engine_skills import LiveSkill, any_live_skill, live_skills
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
        self, scope: SkillScope, heads: int, name: str | None, limit: int,
    ) -> list[tuple[str, LearnedSkill]]:
        """Read live skills and their scope in one snapshot, in batches within the read budget."""
        now = self._clock()
        async with self._reads.open_mechanical(scope.unit, GraphReadTime(now), _BUDGET) as probe:
            if not await any_live_skill(probe._conn, scope.unit):
                return []  # most units hold none: no audience read for them
        room = ReadingRoom(scope.platform, scope.conversation_id, expected_unit=scope.unit)
        found: list[tuple[str, LearnedSkill]] = []
        async with self._reads.open_audience(
            room, frozenset(), GraphReadTime(now), _BUDGET,
        ) as session:
            batch: list[LiveSkill] = []
            size = 0
            # The same snapshot as the scope read, as the package's retrieval reads do.
            for row in await live_skills(session._conn, scope.unit, now, heads, name):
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


async def _in_scope(
    session: SqlGraphRead, rows: list[LiveSkill],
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
