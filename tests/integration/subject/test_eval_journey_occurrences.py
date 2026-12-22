"""Each occurrence of a recurring reminder is read from its own claim and delivery."""

from dataclasses import replace
from datetime import timedelta

import sqlalchemy as sa

from evals.journey_graph import JourneyGraph
from nora.domain.graph_stimuli import GraphStimulus
from nora.infra.sql.cognitive_graph_schema import (
    GRAPH_RESTORE_REVOCATION,
    GRAPH_STIMULUS_CLAIM,
    INTENTION,
    NORA_ACT_OUTCOME,
)
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.memory import Act, ActAuthority, Outcome
from nora.memory.domain.acts import ActIdentity
from tests.infra.test_pass_leftovers import CONTEXT, wiring
from tests.infra.test_proactive_claims import DUE, seed_due
from tests.infra.test_retrieval_scope import AT, ROOM, UNIT, write_edge
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.integration.subject.test_eval_journey_graph import _message_source_id

_ROOM = ("signal", ROOM)


async def _series(scenario):
    await scenario.item("ask", at=AT)
    item = await _message_source_id(scenario, "ask")
    await seed_due(scenario, "series", trigger={
        "kind": "time", "at": DUE.isoformat(), "zone": "UTC",
        "recurrence": {"every": "hourly", "count": 3}},
        done_when_form="act_event", done_when={"own_delivery": True}, **{"pass": "w1"})
    await write_edge(scenario, "series", "ask", "cites")
    due = [int((DUE + timedelta(hours=hours)).timestamp() * 1000) for hours in range(3)]
    return {"cites_items": [item], "states": ["open"], "done_when": "own_delivery"}, due


async def _send(scenario, pass_id, *, fulfils=True):
    context = replace(CONTEXT, pass_id=pass_id, occasion="wake")
    authority = ActAuthority(UNIT, intention="series", room=context.room, pass_context=context)
    act = Act(ActIdentity("platform.reply", pass_id, 0), "delivery",
              f"signal:{ROOM}", authority, "unknown", fulfils=fulfils)
    _, store = wiring(scenario)
    assert await store.reserve(act)
    await store.observe(act, Outcome("done"))
    async with scenario.engine.connect() as conn:
        return await conn.scalar(sa.select(NORA_ACT_OUTCOME.c.graph_id).where(
            NORA_ACT_OUTCOME.c.act_id == act.identity.id))


async def _close_claim(scenario, pass_id, hours):
    at = DUE + timedelta(hours=hours)
    async with scenario.engine.begin() as conn:
        if hours:  # seed_due publishes only the first occurrence.
            await SqlGraphStimuli.append_in(conn, GraphStimulus(
                UNIT, "intention_due", "series", at, "clock", occurrence=at.isoformat()))
        await conn.execute(sa.insert(GRAPH_STIMULUS_CLAIM).values(
            unit=UNIT, kind="intention_due", graph_id="series", occurrence=at.isoformat(),
            claimant="proactive", pass_id=pass_id, state="closed", claimed=at, settled=at))


async def _end_series(scenario, ending):
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(INTENTION).where(INTENTION.c.id == "series").values(
            state="ended", ending=ending, ended_at=DUE + timedelta(hours=3)))


async def test_intentions_set_check_reads_each_occurrence_of_a_recurring_reminder(scenario):
    spec, due = await _series(scenario)
    graph = JourneyGraph(scenario.engine, UNIT, _ROOM, rooms=(_ROOM,))

    # One series asked for at three times is three reminders.
    assert await graph.matches("intentions", {**spec, "due_at_ms": due})
    assert not await graph.matches("intentions", {**spec, "due_at_ms": due[:1]})

    # The first occurrence is sent; the series stays open for the other two.
    await _send(scenario, "fire-1")
    first = {**spec, "states": ["ended"], "ending": "achieved", "delivered": True}
    # A delivery counts for the occurrence its pass claimed, not for the series at large.
    assert not await graph.matches("intentions", {**first, "due_by_ms": due[0]})
    await _close_claim(scenario, "fire-1", 0)
    assert await graph.matches("intentions", {**first, "due_by_ms": due[0]})
    assert not await graph.matches("intentions", {**first, "due_by_ms": due[1]})
    assert await graph.matches("intentions", {
        **spec, "due_from_ms": due[1], "due_at_ms": due[1:]})


async def test_a_heads_up_never_delivers_an_occurrence_and_each_keeps_its_own_ending(scenario):
    spec, due = await _series(scenario)
    graph = JourneyGraph(scenario.engine, UNIT, _ROOM, rooms=(_ROOM,))
    await _send(scenario, "fire-1")
    await _close_claim(scenario, "fire-1", 0)
    # The second occurrence got only a heads-up, then its claim closed in silence.
    await _send(scenario, "fire-2", fulfils=False)
    await _close_claim(scenario, "fire-2", 1)
    second = {"due_from_ms": due[1], "due_by_ms": due[1]}
    first = {**spec, "states": ["ended"], "ending": "achieved", "delivered": True,
             "due_by_ms": due[0]}

    assert await graph.matches("intentions", {**spec, **second})
    assert not await graph.matches("intentions", {**first, **second})

    # The series ending is the head's; each earlier occurrence keeps its own.
    await _end_series(scenario, "dropped")
    assert await graph.matches("intentions", first)
    dropped = {**spec, **second, "states": ["ended"], "ending": "dropped"}
    assert await graph.matches("intentions", dropped)
    assert not await graph.matches("intentions", {**dropped, "delivered": True})
    await _end_series(scenario, "achieved")
    assert not await graph.matches("intentions", {**dropped, "ending": "achieved"})


async def test_the_last_occurrence_takes_its_own_ending_like_every_other(scenario):
    spec, due = await _series(scenario)
    graph = JourneyGraph(scenario.engine, UNIT, _ROOM, rooms=(_ROOM,))
    for hours, pass_id, sends in ((0, "fire-1", True), (1, "fire-2", False),
                                  (2, "fire-3", True)):
        if sends:
            await _send(scenario, pass_id)
        await _close_claim(scenario, pass_id, hours)  # the second closed in silence
    ended = {**spec, "states": ["ended"]}

    await _end_series(scenario, "leaked")
    assert await graph.matches("intentions", {**ended, "ending": "achieved",
                                              "due_from_ms": due[2]})
    assert await graph.matches("intentions", {**ended, "ending": "leaked",
                                              "due_from_ms": due[1], "due_by_ms": due[1]})


async def test_an_achieved_head_does_not_achieve_an_owed_last_occurrence(scenario):
    spec, due = await _series(scenario)
    graph = JourneyGraph(scenario.engine, UNIT, _ROOM, rooms=(_ROOM,))
    for hours, pass_id in ((0, "fire-1"), (1, "fire-2")):
        await _send(scenario, pass_id)
        await _close_claim(scenario, pass_id, hours)
    await _end_series(scenario, "achieved")
    achieved = {**spec, "states": ["ended"], "ending": "achieved"}

    assert await graph.matches("intentions", {**achieved, "due_by_ms": due[1]})
    assert not await graph.matches("intentions", {**achieved, "due_from_ms": due[2]})


async def test_a_revoked_delivery_outcome_does_not_deliver_its_occurrence(scenario):
    spec, due = await _series(scenario)
    graph = JourneyGraph(scenario.engine, UNIT, _ROOM, rooms=(_ROOM,))
    outcome = await _send(scenario, "fire-1")
    await _close_claim(scenario, "fire-1", 0)
    first = {**spec, "states": ["ended"], "ending": "achieved", "due_by_ms": due[0]}
    assert await graph.matches("intentions", first)

    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(GRAPH_RESTORE_REVOCATION).values(
            unit=UNIT, key_kind="graph", key_value=outcome))
    assert not await graph.matches("intentions", first)
    assert await graph.matches("intentions", {**spec, "due_by_ms": due[0]})
