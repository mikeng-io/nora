"""An ended parent's children wait for reconsideration before any delivery."""

from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS, INTENTION
from nora.memory.adapters.delivery_arbitration import SqlDeliveryHistory
from nora.memory.adapters.proactive_claims import SqlProactiveClaims
from nora.memory.adapters.verify import SqlIntentionVerification
from nora.subject.window_run import _proactive_state
from tests.infra.test_proactive_claims import DUE, seed_due
from tests.infra.test_retrieval_scope import AT, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_situation_staleness import intention, serves
from tests.infra.test_touch_reads_at_clock import _forget

_JOB = {"act_id": "act:generated-job"}
_REPORT = {"kind": "condition", "form": "act_event", "value": _JOB}


async def _due(scenario) -> set[str]:
    return {due.intention for due in await SqlProactiveClaims(scenario.engine).due_intentions(DUE)}


async def _end(scenario, parent: str, ended: str) -> None:
    await intention(scenario, ended, state="ended", ending="achieved", replaces=parent,
                    ended_at=AT + timedelta(seconds=30), done_when=_JOB,
                    asserted_at=AT + timedelta(seconds=30))
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(INTENTION).where(INTENTION.c.id == parent).values(
            state="superseded",
        ))


async def _ask(scenario, at) -> list[dict]:
    async with SqlIntentionVerification(scenario.engine, scenario.graph).batch(UNIT) as batch:
        await batch.request_reconsideration(lambda: at)
    async with scenario.engine.connect() as conn:
        rows = await conn.execute(sa.select(GRAPH_STIMULUS).where(
            GRAPH_STIMULUS.c.kind == "dependency",
        ).order_by(GRAPH_STIMULUS.c.occurrence))
        return [dict(row) for row in rows.mappings()]


async def _sendable(scenario, graph_id: str) -> bool:
    evidence = await SqlDeliveryHistory(scenario.engine).read(UNIT, graph_id, {f"signal:{ROOM}"})
    return evidence is not None and evidence.current


async def _family(scenario) -> None:
    await intention(scenario, "plan", done_when=_JOB)
    await seed_due(scenario, "remind")
    await seed_due(scenario, "report", trigger=_REPORT)
    await serves(scenario, "remind", "plan")
    await serves(scenario, "report", "plan")


async def test_children_of_an_ended_parent_wait_until_revised_after_the_request(scenario):
    await _family(scenario)
    assert await _due(scenario) == {"remind", "report"}
    assert await _sendable(scenario, "remind")

    await _end(scenario, "plan", "plan:ended")
    assert await _due(scenario) == {"report"}  # the job's own report goes ahead
    assert not await _sendable(scenario, "remind") and await _sendable(scenario, "report")

    asked_at = AT + timedelta(minutes=1)
    [request] = await _ask(scenario, asked_at)
    assert (request["graph_id"], request["occurrence"], request["dependents"]) == (
        "plan:ended", "children:remind", ["remind"],
    )
    assert request["room"] == f"signal:{ROOM}"
    assert len(await _ask(scenario, asked_at + timedelta(minutes=1))) == 1

    await seed_due(scenario, "remind:early", asserted_at=asked_at - timedelta(seconds=1))
    await serves(scenario, "remind:early", "plan")
    await seed_due(scenario, "remind:kept", asserted_at=asked_at + timedelta(seconds=1))
    await serves(scenario, "remind:kept", "plan")
    assert await _due(scenario) == {"report", "remind:kept"}
    assert await _sendable(scenario, "remind:kept")


@pytest.mark.parametrize("forgotten", ["plan:ended", "remind"])
async def test_a_forgotten_parent_or_child_holds_and_asks_nothing(scenario, forgotten):
    await _family(scenario)
    await _end(scenario, "plan", "plan:ended")
    await _forget(scenario, forgotten)
    assert await _ask(scenario, AT + timedelta(minutes=1)) == []
    if forgotten == "plan:ended":
        assert await _due(scenario) == {"remind", "report"}


async def test_a_replay_window_does_not_wait_on_a_held_child(scenario):
    await intention(scenario, "plan", done_when=_JOB)
    await seed_due(scenario, "remind")
    await serves(scenario, "remind", "plan")
    state = await _proactive_state(scenario.engine, UNIT, DUE, frozenset())
    assert state == (False, False, DUE)
    await _end(scenario, "plan", "plan:ended")
    assert await _proactive_state(scenario.engine, UNIT, DUE, frozenset()) == (False, False, None)
