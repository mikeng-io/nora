"""Which reflections a saved database holds, by the id each one answers to."""

from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.domain.graph_stimuli import GraphStimulus
from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS, GRAPH_STIMULUS_CLAIM
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.schema import ROW_HISTORY
from nora.memory import WakeClaim, WakeGroup
from nora.subject.eval_evidence import EvidenceError
from nora.subject.past_reflections import closed_reflections, recorded_reflection
from tests.infra.test_retrieval_scope import AT, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario

LATER = AT + timedelta(hours=1)


async def _took_up(scenario, claim: WakeClaim, *, state: str = "closed") -> str:
    for stimulus in claim.stimuli:
        await scenario.item(stimulus.graph_id, at=AT)
        await SqlGraphStimuli(scenario.engine).append(stimulus)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(GRAPH_STIMULUS_CLAIM), [{
            "unit": UNIT, "kind": s.kind, "graph_id": s.graph_id, "occurrence": s.occurrence,
            "claimant": "wake", "state": state, "claimed": claim.claimed,
            "settled": claim.claimed, "pass_id": claim.pass_id,
            "trigger_rule": claim.trigger_rule, "trigger_room": claim.group.room,
        } for s in claim.stimuli])
    return claim.pass_id


def _claim(*ids: str, room: str | None = None, at=AT) -> WakeClaim:
    return WakeClaim(WakeGroup(UNIT, room), tuple(
        GraphStimulus(UNIT, "new_item", id_, AT, "messages", ROOM) for id_ in ids), at, "settled")


async def test_only_whole_closed_reflections_of_the_shared_rooms_are_found(scenario):
    whole = _claim("first", "second")
    found = await _took_up(scenario, whole)
    await _took_up(scenario, _claim("alone", room=ROOM))
    await _took_up(scenario, _claim("given-back"), state="released")
    await _took_up(scenario, _claim("too-late", at=LATER))

    (one,) = await closed_reflections(
        scenario.engine.url.render_as_string(hide_password=False), UNIT, AT, LATER)
    assert one.pass_id == found and len(one.keys) == 2
    assert one.id_at(UNIT, LATER) == _claim("first", "second", at=LATER).pass_id


CUT = LATER - timedelta(milliseconds=1)


@pytest.fixture
async def real(scenario) -> WakeClaim:
    """One whole reflection of LATER, with what woke it recorded at AT."""
    claim = _claim("first", "second", at=LATER)
    await _took_up(scenario, claim)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_STIMULUS).values(recorded_at=AT))
    return claim


def _url(scenario) -> str:
    return scenario.engine.url.render_as_string(hide_password=False)


@pytest.mark.parametrize("cut", [AT, CUT])
async def test_a_recorded_reflection_is_read_as_it_was_taken_up(scenario, real, cut):
    assert await recorded_reflection(_url(scenario), real.pass_id, cut) == real


@pytest.mark.parametrize(("change", "cut", "reason"), [
    (None, AT - timedelta(microseconds=1), "the cut is not between"),
    (None, LATER, "the cut is not between"),
    (sa.update(ROW_HISTORY).where(ROW_HISTORY.c.table_name == "graph_stimulus_claim").values(
        recorded_at=CUT), CUT, "the cut is not between"),
    (sa.update(GRAPH_STIMULUS_CLAIM).values(claimed=LATER + timedelta(microseconds=1)), CUT,
     "another pass id"),
    (sa.delete(GRAPH_STIMULUS_CLAIM).where(GRAPH_STIMULUS_CLAIM.c.graph_id == "first"), CUT,
     "another pass id"),
    (sa.delete(GRAPH_STIMULUS).where(GRAPH_STIMULUS.c.graph_id == "first"), CUT,
     "not every trigger"),
    (sa.update(GRAPH_STIMULUS_CLAIM).where(GRAPH_STIMULUS_CLAIM.c.graph_id == "first").values(
        state="released"), CUT, "not every trigger"),
], ids=["cut before a trigger", "cut at the start", "taken up by the cut", "another start",
        "a claim is gone", "a trigger is gone", "given back"])
async def test_a_reflection_that_cannot_be_run_as_it_was_is_refused(
    scenario, real, change, cut, reason,
):
    if change is not None:
        async with scenario.engine.begin() as conn:
            await conn.execute(sa.text("SET LOCAL session_replication_role = replica"))
            await conn.execute(change)
    with pytest.raises(EvidenceError, match=reason):
        await recorded_reflection(_url(scenario), real.pass_id, cut)
