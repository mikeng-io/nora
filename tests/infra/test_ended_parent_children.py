"""An ended parent's children wait for reconsideration before any delivery."""

from datetime import timedelta

import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS, INTENTION
from nora.memory.adapters.ended_parents import request_reconsideration
from nora.memory.adapters.proactive_claims import SqlProactiveClaims
from tests.infra.test_proactive_claims import DUE, seed_due
from tests.infra.test_retrieval_scope import AT, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_situation_staleness import intention, serves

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
    async with scenario.engine.begin() as conn:
        await request_reconsideration(conn, lambda: at, unit=UNIT)
        rows = await conn.execute(sa.select(GRAPH_STIMULUS).where(
            GRAPH_STIMULUS.c.kind == "dependency",
        ))
        return [dict(row) for row in rows.mappings()]


async def test_children_of_an_ended_parent_wait_until_revised_after_the_request(scenario):
    await intention(scenario, "plan", done_when=_JOB)
    await seed_due(scenario, "remind")
    await seed_due(scenario, "report", trigger=_REPORT)
    await serves(scenario, "remind", "plan")
    await serves(scenario, "report", "plan")
    assert await _due(scenario) == {"remind", "report"}

    await _end(scenario, "plan", "plan:ended")
    assert await _due(scenario) == {"report"}  # the job's own report goes ahead

    asked_at = AT + timedelta(minutes=1)
    [request] = await _ask(scenario, asked_at)
    assert (request["graph_id"], request["occurrence"], request["dependents"]) == (
        "plan:ended", "children", ["remind"],
    )
    assert len(await _ask(scenario, asked_at + timedelta(minutes=1))) == 1

    await seed_due(scenario, "remind:early", asserted_at=asked_at - timedelta(seconds=1))
    await serves(scenario, "remind:early", "plan")
    await seed_due(scenario, "remind:kept", asserted_at=asked_at + timedelta(seconds=1))
    await serves(scenario, "remind:kept", "plan")
    assert await _due(scenario) == {"report", "remind:kept"}
