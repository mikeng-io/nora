"""Read use case for the learned skills one member may see of one unit, for `system` `skills`.

What decides it is the memory area's: the member authority, on the skill and on everything it was
learned from (cognition/query-engine.md «Authority»). A skill leaves as its account, never its
steps; access asked again before release, and a change makes the read unavailable."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from nora.domain.api import Page, Read
from nora.domain.managed_ports import BindingStore
from nora.memory.app.api_reads import (
    DEFAULT_READ_TIMEOUT_SECONDS,
    ReleaseGuard,
    TextScreen,
    Unsettled,
    now_utc,
)
from nora.memory.app.member_reads import MemberAccess, MemberGraph, read_twice
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadResult, SkillAccount
from nora.memory.domain.query_engine import MemberGraphRead as MemberRead

_SOURCE = "graph.skills"
#: Rows are opened in batches of this size; a unit's skills are capped well below it.
SKILL_BUDGET = GraphReadBudget(512, 512, 1, 512, 512, 5.0)

SkillState = Literal["new", "holding", "weakened"]


@dataclass(frozen=True)
class ShownSkill:
    name: str
    when: str
    #: The tools it needs, so a reader can leave out one that cannot be used here.
    tools: tuple[str, ...]
    learned_at: datetime
    #: How many deeds and members' corrections it was learned from.
    rests_on: int
    state: SkillState


class LearnedSkillReads:
    def __init__(
        self, *, graph: MemberGraph, bindings: BindingStore, viewer_access: MemberAccess,
        screen: TextScreen, clock: Callable[[], datetime] = now_utc,
        read_timeout: float = DEFAULT_READ_TIMEOUT_SECONDS,
    ) -> None:
        self._graph = graph
        self._viewer_access = viewer_access
        self._timeout = read_timeout
        self._guard = ReleaseGuard(source=_SOURCE, bindings=bindings, screen=screen, clock=clock)

    async def shown(self, viewer: str, unit: str) -> Read[Page[ShownSkill]]:
        """The unit's live learned skills the viewer may see, newest first."""

        async def _work(read: MemberRead) -> GraphReadResult[SkillAccount]:
            found = await read.learned_skills()
            if found.status == "unavailable":
                raise Unsettled
            return found

        async def _answer() -> Page[ShownSkill]:
            found, _ = await read_twice(
                self._graph, self._guard, self._viewer_access, self._timeout, SKILL_BUDGET,
                viewer, unit, _work, lambda _: (),
            )
            items = tuple(shown for skill in found.values if (shown := self._shown(skill)))
            return Page(items=items, order="learned_at desc", complete=found.status == "ok")

        return await self._guard.answer(_answer)

    def _shown(self, skill: SkillAccount) -> ShownSkill | None:
        name, when = self._guard.safe_text(skill.name), self._guard.safe_text(skill.when)
        if name is None or when is None:
            return None
        return ShownSkill(name, when, skill.tools, skill.learned_at, skill.rests_on,
                          skill_state(skill.support, skill.contradiction))


def skill_state(support: int, contradiction: int) -> SkillState:
    """How a skill stands (cognition/learning.md «Learned skills»): contradiction outrunning
    support weakens it, and one nobody has put to use yet is new."""
    if contradiction > support:
        return "weakened"
    return "holding" if support else "new"
