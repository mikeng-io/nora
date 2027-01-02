"""`LearnedSkillSource` has two implementations, the graph read and the fake, so one suite runs
against both: a listing never holds more than its limit, newest first; a load finds a skill by its
name however many newer ones there are; a unit without skills lists none."""

from __future__ import annotations

from datetime import timedelta

import pytest

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.learned_skills import LearnedSkill, SkillScope
from nora.memory.adapters.learned_skills import SqlLearnedSkills
from nora.memory.adapters.query_engine import SqlGraphQueryEngine
from nora.testing.learned_skills import FakeLearnedSkills
from tests.builders import HONG_KONG
from tests.infra.test_pass_anchors import NOW
from tests.infra.test_retrieval_scope import AT, ROOM, UNIT, write_edge
from tests.infra.test_retrieval_scope import scenario as scenario

SCOPE = SkillScope(UNIT, "signal", ROOM)


def _skill(name: str) -> LearnedSkill:
    return LearnedSkill(name, f"Someone asks for {name}.", f"Steps for {name}.", ("web_fetch",))


class _Fake:
    def __init__(self) -> None:
        self.source = FakeLearnedSkills()

    async def add(self, name: str) -> None:
        self.source.rows.setdefault(UNIT, []).insert(0, _skill(name))  # newest first


class _Graph:
    def __init__(self, scenario) -> None:
        self.scenario = scenario
        access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
        lineage = LineagePolicy.from_policy(scenario.policy, access=access)
        self.source = SqlLearnedSkills(
            SqlGraphQueryEngine(scenario.engine, access, lineage, zone=HONG_KONG),
            clock=lambda: NOW,
        )
        self.count = 0

    async def add(self, name: str) -> None:
        self.count += 1
        skill = _skill(name)
        await self.scenario.item(f"evidence-{name}", at=AT)
        await self.scenario.claim(
            f"skill-{name}", part="skill", asserted_at=AT + timedelta(minutes=self.count),
            content={"name": skill.name, "when_to_load": skill.description,
                     "body": skill.instructions, "tools": list(skill.tools)},
        )
        await write_edge(self.scenario, f"skill-{name}", f"evidence-{name}", "cites")


@pytest.fixture(params=["fake", "sql"])
async def world(request, scenario):
    return _Fake() if request.param == "fake" else _Graph(scenario)


def _plain(skill: LearnedSkill | None):
    return None if skill is None else (skill.name, skill.description, skill.instructions,
                                       skill.tools)


async def test_a_listing_holds_at_most_its_limit_newest_first(world):
    for name in ("first", "second", "third"):
        await world.add(name)
    listed = await world.source.available(SCOPE, limit=2)
    assert [skill.name for skill in listed] == ["third", "second"]


async def test_a_load_finds_a_skill_by_name_behind_newer_ones(world):
    for name in ("wanted", "newer", "newest"):
        await world.add(name)
    assert _plain(await world.source.load(SCOPE, "wanted")) == _plain(_skill("wanted"))
    assert await world.source.load(SCOPE, "missing") is None


async def test_a_unit_without_skills_lists_none(world):
    assert list(await world.source.available(SCOPE, limit=8)) == []
