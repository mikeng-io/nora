"""A `LearnedSkillSource` holding fixed rows, for tests and the offline entry point."""

from __future__ import annotations

from collections.abc import Sequence

from nora.domain.learned_skills import LearnedSkill, SkillScope


class FakeLearnedSkills:
    """Rows per unit. `failing` makes every read raise, as an unreachable source does; `loads`
    records each load so a test can see scope re-checked at load."""

    def __init__(
        self, rows: dict[str, Sequence[LearnedSkill]] | None = None, *, failing: bool = False,
    ) -> None:
        self.rows = {unit: list(skills) for unit, skills in (rows or {}).items()}
        self.failing = failing
        self.loads: list[tuple[SkillScope, str]] = []

    async def available(self, scope: SkillScope, *, limit: int) -> Sequence[LearnedSkill]:
        if self.failing:
            raise ConnectionError("learned skill source unreachable")
        return list(self.rows.get(scope.unit, ()))[:limit]

    async def load(self, scope: SkillScope, name: str) -> LearnedSkill | None:
        self.loads.append((scope, name))
        if self.failing:
            raise ConnectionError("learned skill source unreachable")
        return next((s for s in self.rows.get(scope.unit, ()) if s.name == name), None)
