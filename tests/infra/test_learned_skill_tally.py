"""Grading a learned skill after it is loaded, and the standing of an answer to a request: which
loads count, how a reply and the one-day window are read, and whose request counts."""

from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.domain.models import PersonRef
from nora.infra.sql.cognitive_graph_schema import CLAIM, LESSON_TALLY
from nora.infra.sql.schema import MESSAGES, TAG_TRACE
from nora.memory.adapters.lesson_tally import resting_verdict_paths
from nora.memory.adapters.skill_reads import answer_standings, loaded_answers
from nora.memory.app.admission import Stored
from nora.memory.domain.admission import Refusal
from nora.policy import Conversation, Policy
from tests.infra.test_intention_verdict import _tick
from tests.infra.test_retrieval_scope import AT, OTHER, PERSON, ROOM
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_skill_admission import (
    UNIT,
    admit,
    answered_deed,
    ms,
    service,
    three_deeds,
    written_before_its_loads,
)
from tests.infra.test_skill_admission import (
    checker as checker,
)

LOADED = (("skills", {"skill_name": "rain-report"}),)
DAY = timedelta(days=1)


async def a_skill(scenario, checker, *, written=None):
    skill = await written_before_its_loads(
        scenario, await admit(service(scenario, checker), await three_deeds(scenario)))
    if written is not None:
        async with scenario.engine.begin() as conn:
            await conn.execute(sa.update(CLAIM).where(CLAIM.c.id == skill.id).values(
                asserted_at=written))
    return skill


async def loads_of(scenario, skill, now):
    async with scenario.engine.connect() as conn:
        row = (await conn.execute(sa.select(CLAIM).where(CLAIM.c.id == skill.id))).mappings().one()
        return await loaded_answers(conn, UNIT, row, resting_verdict_paths(UNIT, skill.id), now)


async def standing_of(scenario, key, now):
    async with scenario.engine.connect() as conn:
        found = await answer_standings(conn, UNIT, {key: (f"pass:{key}", f"ask:{key}")}, now)
    return found[key].standing


async def test_a_load_from_before_the_skill_was_written_does_not_grade_it(scenario, checker):
    """A revision or a relearned skill is a new row: what its predecessor met is not its own."""
    skill = await a_skill(scenario, checker)
    await answered_deed(scenario, "used", calls=LOADED, status="unavailable")
    assert await loads_of(scenario, skill, AT + 2 * DAY) == (0, 1)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(CLAIM).where(CLAIM.c.id == skill.id).values(
            asserted_at=AT + timedelta(minutes=5)))
    assert await loads_of(scenario, skill, AT + 2 * DAY) == (0, 0)


@pytest.mark.parametrize("delivered", [True, False])
async def test_a_tool_unavailable_after_loading_contradicts_whatever_was_said(
    scenario, checker, delivered,
):
    """A source that stops answering is contradiction, not silence, and never support, even when
    the apology she sent stood a day unanswered."""
    skill = await a_skill(scenario, checker)
    await answered_deed(scenario, "down", calls=LOADED, status="unavailable", delivered=delivered)
    assert await loads_of(scenario, skill, AT + 2 * DAY) == (0, 1)


@pytest.mark.parametrize(("now", "standing"), [
    (AT + DAY - timedelta(milliseconds=1), "young"),
    (AT + DAY, "stood"),
])
async def test_an_answer_stands_a_day_after_it_was_sent(scenario, now, standing):
    await answered_deed(scenario, "a")
    assert await standing_of(scenario, "a", now) == standing


async def test_the_day_runs_from_the_last_answer_and_not_from_the_pass(scenario):
    """The deed is recorded at AT but the answer went out two hours later."""
    await answered_deed(scenario, "late", said_at=AT + timedelta(hours=2))
    assert await standing_of(scenario, "late", AT + DAY + timedelta(hours=1)) == "young"
    assert await standing_of(scenario, "late", AT + DAY + timedelta(hours=2)) == "stood"


@pytest.mark.parametrize(("after", "standing"), [(DAY, "replied"), (DAY + timedelta(
    milliseconds=1), "stood")])
async def test_a_reply_counts_only_inside_the_day(scenario, after, standing):
    await answered_deed(scenario, "r", reply=after)
    assert await standing_of(scenario, "r", AT + 3 * DAY) == standing


async def test_with_two_answers_each_reply_window_and_the_day_run_from_its_own_answer(scenario):
    """The pass answered at AT and again two hours later. A reply to the first answer after its
    own day is no reply, though it falls inside the second answer's day."""
    await answered_deed(scenario, "two")
    await scenario.item("said:two-b", "Now 4mm.", room=ROOM, person=PERSON,
                        at=AT + timedelta(hours=2), is_nora=1)
    await scenario.item("reply:two", "Thanks.", room=ROOM, person=PERSON,
                        at=AT + DAY + timedelta(hours=1), quoted_ts=ms(AT))
    async with scenario.engine.begin() as conn:
        second = await conn.scalar(sa.select(MESSAGES.c.id).where(
            MESSAGES.c.graph_id == "said:two-b"))
        await conn.execute(sa.update(TAG_TRACE).where(TAG_TRACE.c.tag_id == "pass:two").values(
            sent_message_ids=TAG_TRACE.c.sent_message_ids.op("||")(sa.func.jsonb_build_array(
                second))))
    assert await standing_of(scenario, "two", AT + DAY + timedelta(hours=1)) == "young"
    assert await standing_of(scenario, "two", AT + DAY + timedelta(hours=2)) == "stood"


async def test_a_replay_never_reads_a_reply_from_its_future(scenario):
    await answered_deed(scenario, "f", reply=timedelta(hours=3))
    assert await standing_of(scenario, "f", AT + timedelta(hours=1)) == "young"
    assert await standing_of(scenario, "f", AT + timedelta(hours=4)) == "replied"


@pytest.mark.parametrize("asker", ["outsider", "suspended"])
async def test_an_answer_counts_only_for_an_active_members_request(scenario, checker, asker):
    """Identity resolves across units, so an outsider or a suspended person still has a person
    id; neither is a member asking here."""
    outsider = "fixture-outsider"
    scenario.persons = replace(
        scenario.persons, by_person={
            **scenario.persons.by_person, outsider: PersonRef(outsider, "Fixture outsider"),
        },
        _suspended=frozenset({OTHER}) if asker == "suspended" else frozenset(),
    )
    scenario.policy = Policy((*scenario.policy.rooms(), Conversation(
        "signal", frozenset({"elsewhere"}), frozenset({outsider}), primary_id="elsewhere",
        unit="fixture-other-unit",
    )))
    deeds = [await answered_deed(scenario, f"a{n}") for n in range(2)]
    odd = await answered_deed(scenario, "odd", person=outsider if asker == "outsider" else OTHER)
    outcome = await admit(service(scenario, checker), (*deeds, odd))
    assert outcome == Refusal("deed_not_achieved", "citations", odd)
    member = await answered_deed(scenario, "member", person=PERSON)
    assert isinstance(await admit(service(scenario, checker), (*deeds, member)), Stored)


async def test_the_tick_leaves_a_skill_alone_once_its_loads_are_settled(scenario, checker):
    """Only a pass inside the recount window can still change a tally, so a quiet skill costs the
    tick one indexed probe and no recount."""
    skill = await a_skill(scenario, checker)
    await answered_deed(scenario, "used", calls=LOADED)
    # Ticks out of order on purpose: the later tick finds nothing recent, the earlier one does.
    await _tick(scenario.engine, AT + 3 * DAY)
    async with scenario.engine.connect() as conn:
        tally = (await conn.execute(sa.select(LESSON_TALLY.c.support).where(
            LESSON_TALLY.c.claim_id == skill.id))).scalar_one_or_none()
    assert tally in (None, 0)
    await _tick(scenario.engine, AT + DAY + timedelta(hours=1))
    async with scenario.engine.connect() as conn:
        tally = (await conn.execute(sa.select(LESSON_TALLY.c.support).where(
            LESSON_TALLY.c.claim_id == skill.id))).scalar_one()
    assert tally == 1
