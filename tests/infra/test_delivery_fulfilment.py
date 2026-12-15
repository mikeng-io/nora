"""Follow a progress send and the answer through claim settlement and observation."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import sqlalchemy as sa

from nora.domain.ports import ReactionResult
from nora.infra.sql.cognitive_graph_schema import EDGE, INTENTION, NORA_ACT, NORA_ACT_OUTCOME
from nora.memory import wire
from nora.memory.adapters.delivery_arbitration import SqlDeliveryHistory
from tests.fakes import SinkSender
from tests.infra.test_cognitive_graph_admission import _rows
from tests.infra.test_condition_matcher import _health
from tests.infra.test_condition_triggers import _TEXT, _schedule
from tests.infra.test_proactive_claims import claim_rows, seed_due
from tests.infra.test_proactive_pass import _SEND, ScriptedRunner, _group_with_roster, setup
from tests.infra.test_retrieval_scope import PERSON, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario


@pytest.mark.parametrize("progress", [
    {"text": "Looking it up", "heads_up": True},
    {"reaction": "👍", "reply_to": 1},
], ids=["heads-up", "reaction"])
async def test_only_the_answer_settles_a_delivery(scenario, progress):
    scheduled = await seed_due(scenario, done_when={"own_delivery": True})
    await scenario.item("question")
    sender = SinkSender()
    sender.react = AsyncMock(return_value=ReactionResult(ok=True, supported=True))
    runner = ScriptedRunner((("message_send", progress),), (_SEND,))
    poller, _, _ = setup(scenario, runner, [], sender=sender)
    history = SqlDeliveryHistory(scenario.engine)
    matcher = wire.condition_matcher(scenario.engine)

    for arguments, expected_prior, state in (
        (progress, None, "released"), (_SEND[1], "already_delivered", "closed"),
    ):
        await poller.poll()
        result = runner.results[-1]
        assert result["status"] == "ok"
        guard = runner.calls[-1]["guard"]
        guard._after_tool(SimpleNamespace(
            tool_use={"name": "message_send", "input": arguments},
            result={"content": [{"text": json.dumps(result)}]},
        ))
        assert guard.reply_still_owed is bool(arguments.get("heads_up"))
        evidence = await history.read(UNIT, scheduled, f"signal:{ROOM}")
        assert evidence.current and evidence.prior == expected_prior
        [claim] = await claim_rows(scenario)
        assert claim["state"] == state
        await matcher.run_once()
        [row] = (await _rows(scenario.engine, INTENTION)).values()
        assert row["state"] == ("open" if expected_prior is None else "ended")

    assert len(runner.calls) == 2 and sender.texts[-1] == _SEND[1]["text"]
    async with scenario.engine.connect() as conn:
        outcomes = (await conn.execute(sa.select(
            NORA_ACT.c.fulfils, NORA_ACT_OUTCOME.c.verdict, NORA_ACT_OUTCOME.c.graph_id,
        ).join(
            NORA_ACT_OUTCOME, NORA_ACT_OUTCOME.c.act_id == NORA_ACT.c.id,
        ).order_by(NORA_ACT_OUTCOME.c.id))).all()
        assert [(fulfils, verdict) for fulfils, verdict, _ in outcomes] == [
            (False, "done"), (True, "done"),
        ]
        assert (await conn.scalars(sa.select(EDGE.c.dst_id).where(
            EDGE.c.src_id == scheduled, EDGE.c.type == "closed_by",
        ))).all() == [outcomes[-1].graph_id]


async def test_condition_fire_withholds_a_witness_excluded_from_the_destination(scenario):
    await _schedule(scenario, origin_room=f"signal:{ROOM}")
    await _health(scenario.engine, "signal", "up", unit=UNIT)
    await scenario.item("private-trigger", _TEXT, excluded_identities=[PERSON])
    await wire.condition_matcher(scenario.engine).run_once()
    scenario, roster = _group_with_roster(scenario, (PERSON,))
    runner = ScriptedRunner((_SEND,))
    worker, sender, _ = setup(scenario, runner, [], roster=roster)
    await worker.poll()
    [claim] = await claim_rows(scenario)
    assert (claim["occurrence"], claim["state"]) == ("private-trigger", "released")
    assert not runner.calls and not sender.sent
