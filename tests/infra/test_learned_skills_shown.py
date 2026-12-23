"""Which learned skills one member is told of, on real Postgres, with skills the real admission
wrote from recorded deeds. PERSON views the group room; OTHER views another room and holds the
direct room. What PERSON may not see changes nothing in what PERSON is told."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from types import MappingProxyType
from typing import Any

import pytest
import sqlalchemy as sa

from nora.agent.lineage import LineagePolicy
from nora.domain.api import ReadOutcome
from nora.domain.managed import check_unavailable
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    FORGET_REQUEST,
    INTENTION,
    INTENTION_VERDICT,
    REGISTRY,
)
from nora.infra.sql.schema import MESSAGES
from nora.memory import LearnedSkillReads
from nora.memory.app.admission import Stored
from nora.memory.wire import graph_query_engine
from nora.people import ViewerScopes
from tests.infra.managed_member_access import managed_member_access
from tests.infra.test_retrieval_scope import AT, DM, OTHER, OTHER_ROOM, PERSON, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_skill_admission import (
    STEPS,
    achieved_deed,
    admit,
    answered_deed,
    service,
    teaching,
    three_deeds,
    written_before_its_loads,
)
from tests.infra.test_skill_admission import checker as checker

LOADED = (("skills", {"skill_name": "rain-report"}),)
LATER = AT + timedelta(days=3)


def _scopes(*rooms: str, direct: bool = False) -> ViewerScopes:
    return ViewerScopes(
        units=frozenset({UNIT}), rooms=frozenset(("signal", room) for room in rooms),
        direct_units=frozenset({UNIT}) if direct else frozenset(),
        room_units=MappingProxyType({("signal", room): UNIT for room in rooms}),
    )


class _Told:
    """The member read over the scenario, access answered as managed access would."""

    def __init__(self, scenario: Any) -> None:
        self.scopes: dict[str, Any] = {
            PERSON: _scopes(ROOM, direct=True), OTHER: _scopes(OTHER_ROOM, direct=True)}
        self.calls, self.change_on = 0, 0
        bindings, access = managed_member_access(scenario.persons)
        self.reads = LearnedSkillReads(
            graph=graph_query_engine(
                scenario.engine, access,
                LineagePolicy.from_policy(scenario.policy, access=access),
                viewer_access=self.ask),
            bindings=bindings, viewer_access=self.ask, screen=lambda text: None,
            clock=lambda: LATER)

    async def ask(self, viewer: str) -> Any:
        self.calls += 1
        if self.calls == self.change_on:
            return replace(self.scopes[viewer], rooms=frozenset())
        return self.scopes[viewer]

    async def read(self, viewer: str, unit: str = UNIT) -> Any:
        return await self.reads.shown(viewer, unit)

    async def names(self, viewer: str) -> list[str]:
        read = await self.read(viewer)
        assert read.outcome is ReadOutcome.OK, read
        return [skill.name for skill in read.payload.items]


@pytest.fixture
async def told(scenario) -> _Told:
    for room, person, dm in ((ROOM, PERSON, False), (OTHER_ROOM, OTHER, False), (DM, OTHER, True)):
        await scenario.item(f"line:{room}", "Hello", room=room, person=person, dm=dm,
                            origin_room=f"signal:{room}")
    return _Told(scenario)


async def _rooms_in_full(scenario) -> None:
    """Shared fixtures write a bare room id; a live pass names its room `platform:id`."""
    async with scenario.engine.begin() as conn:
        for table in (MESSAGES, INTENTION, INTENTION_VERDICT):
            bare = table.c.origin_room.not_like("signal:%")
            await conn.execute(sa.update(table).where(bare).values(
                origin_room=sa.literal("signal:") + table.c.origin_room))


async def _learned(scenario, checker, citations, **changes) -> Any:
    await _rooms_in_full(scenario)
    outcome = await admit(service(scenario, checker), citations, **changes)
    assert isinstance(outcome, Stored), outcome
    return outcome


async def test_a_skill_is_told_to_whoever_may_view_the_room_it_was_learned_in(
    scenario, checker, told,
):
    await _learned(scenario, checker, await three_deeds(scenario))
    [skill] = (await told.read(PERSON)).payload.items
    assert (skill.name, skill.tools, skill.rests_on, skill.state) == (
        "rain-report", ("web_fetch",), 3, "new")
    assert skill.when == "Someone asks how much it rained today."
    assert STEPS not in repr(skill)
    assert await told.names(OTHER) == []


async def test_a_skill_from_a_direct_room_is_told_to_its_holder_alone(scenario, checker, told):
    await teaching(scenario, room=DM)
    deed = await achieved_deed(scenario, "dm", room=DM)
    await _learned(scenario, checker, (deed, "teaching"))
    assert await told.names(OTHER) == ["rain-report"]
    assert await told.names(PERSON) == []
    told.scopes[OTHER] = _scopes(OTHER_ROOM)
    assert await told.names(OTHER) == []


async def test_a_skill_learned_in_two_rooms_is_told_to_nobody_who_sees_only_one(
    scenario, checker, told,
):
    deeds = [await achieved_deed(scenario, "a", room=ROOM),
             await achieved_deed(scenario, "b", room=ROOM),
             await achieved_deed(scenario, "c", room=OTHER_ROOM)]
    await _learned(scenario, checker, deeds)
    assert await told.names(PERSON) == await told.names(OTHER) == []


async def test_a_unit_that_is_not_theirs_and_one_that_is_not_there_are_nothing_found(
    scenario, checker, told,
):
    await _learned(scenario, checker, await three_deeds(scenario))
    told.scopes[OTHER] = ViewerScopes(units=frozenset(), rooms=frozenset())
    not_theirs, absent = await told.read(OTHER), await told.read(PERSON, "no-such-unit")
    assert not_theirs.outcome is absent.outcome is ReadOutcome.NOTHING_FOUND
    assert not_theirs.payload is absent.payload is None


async def test_a_skill_goes_with_the_evidence_somebody_asked_to_forget(scenario, checker, told):
    await teaching(scenario)
    deed = await achieved_deed(scenario, "d0")
    await _learned(scenario, checker, (deed, "teaching"))
    assert await told.names(PERSON) == ["rain-report"]
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id="fixture-forget", unit=UNIT, kind="item", table_name="forget_request"))
        await conn.execute(sa.insert(FORGET_REQUEST).values(
            graph_id="fixture-forget", unit=UNIT, author=PERSON, delete_now=False,
            targets=["teaching"], asserted_at=AT))
    assert await told.names(PERSON) == []


async def test_a_retired_skill_is_not_told(scenario, checker, told):
    skill = await _learned(scenario, checker, await three_deeds(scenario))
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(CLAIM).where(CLAIM.c.id == skill.id).values(state="retired"))
    assert await told.names(PERSON) == []


async def test_a_use_in_a_room_the_reader_may_not_see_leaves_no_mark(scenario, checker, told):
    """The same failed use weakens the skill for whoever may see where it failed, and changes
    nothing for whoever may not: not the state, nor that there is something to hide."""
    await written_before_its_loads(
        scenario, await _learned(scenario, checker, await three_deeds(scenario)))
    before = (await told.read(PERSON)).payload
    assert before.items[0].state == "new"
    await answered_deed(scenario, "secret", room=DM, calls=LOADED, status="unavailable")
    assert (await told.read(PERSON)).payload == before
    await answered_deed(scenario, "seen", room=ROOM, calls=LOADED, status="unavailable")
    assert (await told.read(PERSON)).payload.items[0].state == "weakened"


async def test_an_intention_resting_on_it_counts_only_where_the_reader_may_look(
    scenario, checker, told,
):
    skill = await _learned(scenario, checker, await three_deeds(scenario))
    await achieved_deed(scenario, "hidden", room=OTHER_ROOM, rest_on=skill.id, ending="leaked")
    await _rooms_in_full(scenario)
    assert (await told.read(PERSON)).payload.items[0].state == "new"
    await achieved_deed(scenario, "kept", room=ROOM, rest_on=skill.id)
    await _rooms_in_full(scenario)
    assert (await told.read(PERSON)).payload.items[0].state == "holding"


async def test_access_that_ended_while_reading_or_cannot_be_told_is_unavailable(
    scenario, checker, told,
):
    await _learned(scenario, checker, await three_deeds(scenario))
    told.change_on = 2
    assert (await told.read(PERSON)).outcome is ReadOutcome.UNAVAILABLE
    told.scopes[PERSON] = check_unavailable("generated")
    assert (await told.read(PERSON)).outcome is ReadOutcome.UNAVAILABLE
