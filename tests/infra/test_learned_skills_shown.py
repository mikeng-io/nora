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
    GRAPH_DEED,
    INTENTION,
    INTENTION_VERDICT,
    REGISTRY,
)
from nora.infra.sql.schema import MESSAGES, TAG_TRACE
from nora.memory import LearnedSkillReads, OutsideGraph
from nora.memory.adapters.lesson_tally import resting_verdict_paths
from nora.memory.adapters.skill_reads import loaded_answers
from nora.memory.app.admission import Stored
from nora.memory.wire import graph_query_engine
from nora.people import ViewerScopes
from nora.policy import Policy
from tests.builders import HONG_KONG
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
        policy = replace(scenario.policy, _primary=UNIT)
        bindings, access = managed_member_access(scenario.persons, policy=policy)
        self.views: Any = access._authority
        self.access = access
        self.bindings = bindings
        self.graph = graph_query_engine(
            scenario.engine, access, LineagePolicy.from_policy(policy, access=access),
            viewer_access=self.ask, zone=HONG_KONG)
        self.reads = LearnedSkillReads(
            graph=self.graph,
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


async def _in_private(scenario) -> None:
    """What the shared fixtures said in OTHER's direct room was said in their chat with Nora."""
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.text("SET LOCAL session_replication_role = replica"))
        for table in REGISTRY.metadata.sorted_tables:
            if {"unit", "origin_room", "lineage"} <= set(table.c.keys()):
                said = table.c.origin_room == f"signal:{DM}"
                lineage = sa.func.replace(
                    table.c.lineage.cast(sa.Text), f"signal:{DM}", f"portal:{OTHER}",
                ).cast(table.c.lineage.type)
                # No trigger runs here, so what one of them derives is derived by hand.
                derived = {"lineage_room": sa.func.nora_graph_lineage_room(lineage)} if (
                    "lineage_room" in table.c) else {}
                await conn.execute(sa.update(table).where(said).values(
                    origin_room=f"portal:{OTHER}", lineage=lineage, **derived))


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
    await _in_private(scenario)
    assert await told.names(OTHER) == ["rain-report"]
    assert await told.names(PERSON) == []
    told.views.without_direct.add(OTHER)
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


async def _moved(scenario, unit: str) -> None:
    """OTHER_ROOM, where PERSON is now too, and what was recorded so far belong to `unit`."""
    rooms = tuple(replace(room, unit=unit, persons=frozenset({PERSON, OTHER}))
                  if room.primary_id == OTHER_ROOM else room for room in scenario.policy.rooms())
    scenario.policy = Policy(rooms, _by_id={("signal", room.primary_id): room for room in rooms})
    async with scenario.engine.begin() as conn:
        # Keys between tables hold the unit too, so they are looked at again after the move.
        await conn.execute(sa.text("SET LOCAL session_replication_role = replica"))
        for table in REGISTRY.metadata.sorted_tables:
            if "unit" in table.c:
                await conn.execute(sa.update(table).where(table.c.unit == UNIT).values(unit=unit))


async def test_two_units_that_both_hold_a_skill_each_tell_only_their_own(
    scenario, checker, told,  # `told` wrote the rooms' first lines, which say what each room is
):
    await _learned(scenario, checker, await three_deeds(scenario, room=OTHER_ROOM, prefix="o"),
                   name="sea-report")
    await _moved(scenario, "second-unit")
    await scenario.entity("nora-here", pointer_kind="nora", pointer_ref="nora")
    await _learned(scenario, checker, await three_deeds(scenario), target="nora-here",
                   shown=("nora-here",))
    told, both = _Told(scenario), _scopes(ROOM, OTHER_ROOM)
    told.scopes[PERSON] = replace(
        both, units=frozenset({UNIT, "second-unit"}), room_units=MappingProxyType(
            {**both.room_units, ("signal", OTHER_ROOM): "second-unit"}))
    names = {unit: [skill.name for skill in (await told.read(PERSON, unit)).payload.items]
             for unit in (UNIT, "second-unit")}
    assert names == {UNIT: ["rain-report"], "second-unit": ["sea-report"]}
    told.scopes[PERSON] = _scopes(ROOM)
    assert (await told.read(PERSON, "second-unit")).outcome is ReadOutcome.NOTHING_FOUND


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


async def test_a_count_that_nobody_could_look_at_is_not_told_short(scenario, checker, told):
    """A verdict tells of an acquaintance who may be the reader, and who that is cannot be read."""
    skill = await _learned(scenario, checker, await three_deeds(scenario))
    await achieved_deed(scenario, "kept", room=ROOM, rest_on=skill.id)
    await _rooms_in_full(scenario)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(INTENTION_VERDICT).where(
            INTENTION_VERDICT.c.intention_id == "want:kept").values(lineage=[
                ["message", None, f"signal:{ROOM}"], ["acquaintance", "entity:who", None]]))
    assert (await told.read(PERSON)).outcome is ReadOutcome.UNAVAILABLE

    async def nobody(_: str) -> tuple:
        return ()

    told.access.acquaintance_links = nobody
    assert (await told.read(PERSON)).payload.items[0].state == "holding"


async def test_a_tool_that_was_down_for_a_hidden_intention_is_not_counted(
    scenario, checker, told,
):
    """The intention has no ending, so only the deed that served it could weaken the skill."""
    skill = await _learned(scenario, checker, await three_deeds(scenario))
    for key, room, state in (("hidden", OTHER_ROOM, "new"), ("seen", ROOM, "weakened")):
        await achieved_deed(scenario, key, room=room, rest_on=skill.id, status="unavailable")
        async with scenario.engine.begin() as conn:
            await conn.execute(sa.delete(INTENTION_VERDICT).where(
                INTENTION_VERDICT.c.intention_id == f"want:{key}"))
        await _rooms_in_full(scenario)
        assert (await told.read(PERSON)).payload.items[0].state == state


@pytest.mark.parametrize(("room", "seen"), [(OTHER_ROOM, "holding"), (ROOM, "new")])
async def test_a_reply_in_a_room_the_reader_may_not_see_takes_nothing_back(
    scenario, checker, told, room, seen,
):
    """She answered in ROOM and said it in `room` too, where a member replied to it. Nora herself
    counts that reply wherever it was sent."""
    skill = await written_before_its_loads(
        scenario, await _learned(scenario, checker, await three_deeds(scenario)))
    await answered_deed(scenario, "used", calls=LOADED)
    await scenario.item("said:again", "3mm so far.", room=room, person=OTHER, at=AT, is_nora=1)
    async with scenario.engine.begin() as conn:
        again = await conn.scalar(sa.select(MESSAGES.c.id).where(
            MESSAGES.c.graph_id == "said:again"))
        await conn.execute(sa.update(TAG_TRACE).where(TAG_TRACE.c.tag_id == "pass:used").values(
            sent_message_ids=TAG_TRACE.c.sent_message_ids.op("||")(
                sa.func.jsonb_build_array(again))))
    await _rooms_in_full(scenario)
    assert (await told.read(PERSON)).payload.items[0].state == "holding"
    await scenario.item("reply:again", "That is wrong.", room=room, person=OTHER,
                        at=AT + timedelta(hours=2), quoted_ts=int(AT.timestamp() * 1000))
    await _rooms_in_full(scenario)
    assert (await told.read(PERSON)).payload.items[0].state == seen
    async with scenario.engine.connect() as conn:
        row = (await conn.execute(sa.select(CLAIM).where(CLAIM.c.id == skill.id))).mappings().one()
        hers = await loaded_answers(
            conn, UNIT, row, resting_verdict_paths(UNIT, skill.id), LATER)
    assert hers == (0, 0)


async def test_access_that_ended_while_reading_or_cannot_be_told_is_unavailable(
    scenario, checker, told,
):
    await _learned(scenario, checker, await three_deeds(scenario))
    told.change_on = 2
    assert (await told.read(PERSON)).outcome is ReadOutcome.UNAVAILABLE
    told.scopes[PERSON] = check_unavailable("generated")
    assert (await told.read(PERSON)).outcome is ReadOutcome.UNAVAILABLE


@pytest.mark.parametrize(("room", "viewer", "told_once_external"), [
    (ROOM, PERSON, True), (DM, OTHER, False)])
async def test_a_skill_resting_on_an_internal_or_a_private_row_is_not_told_to_an_mcp_client(
    scenario, checker, told, room, viewer, told_once_external,
):
    if room == ROOM:
        citations = await three_deeds(scenario)
    else:
        await teaching(scenario, room=DM)
        citations = (await achieved_deed(scenario, "dm", room=DM), "teaching")
    await _learned(scenario, checker, citations)
    if room == DM:
        await _in_private(scenario)
    assert await told.names(viewer) == ["rain-report"], "the person is told"
    told.reads = LearnedSkillReads(
        graph=OutsideGraph(told.graph), bindings=told.bindings, viewer_access=told.ask,
        screen=lambda text: None, clock=lambda: LATER)
    assert await told.names(viewer) == [], "her deeds are internal"
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(CLAIM).values(exposure="external"))
    assert await told.names(viewer) == [], "what it was learned from still is"
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_DEED).values(exposure="external"))
    assert await told.names(viewer) == (["rain-report"] if told_once_external else [])
