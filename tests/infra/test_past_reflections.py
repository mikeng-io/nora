"""Which reflections a saved database holds, by the id each one answers to."""

from datetime import timedelta

import sqlalchemy as sa

from nora.domain.graph_stimuli import GraphStimulus
from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS_CLAIM
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.memory import WakeClaim, WakeGroup
from nora.subject.past_reflections import closed_reflections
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
