"""A due reply a person stopped, through the real pass: told as stopped, and no failed send."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import GRAPH_DEED, NORA_ACT, NORA_PASS_OUTPUT
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.schema import MESSAGES
from nora.memory import STOPPED
from nora.memory.domain.operations import MemoryOperationIn
from nora.memory.wire import thread_stops
from tests.infra.test_cognitive_graph_admission import _rows
from tests.infra.test_pass_leftovers import wiring
from tests.infra.test_proactive_claims import seed_due
from tests.infra.test_proactive_pass import ScriptedRunner, setup
from tests.infra.test_retrieval_scope import PERSON, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario


async def _stop(scenario) -> None:
    _, acts = wiring(scenario)
    written = await thread_stops(scenario.engine, acts._registration).stop(
        MemoryOperationIn(PERSON, uuid4(), "stop", UNIT, "thread", "0" * 64, "complete"),
        intention="scheduled", owed_to=PERSON, at=datetime.now(UTC),
    )
    assert written.status == "written"


@pytest.mark.parametrize("late", [False, True], ids=["before the recheck", "after its row"])
async def test_a_reply_whose_matter_was_stopped_is_told_so_and_counts_as_no_failure(
    scenario, monkeypatch, late,
):
    await seed_due(scenario)

    class StopsFirst(ScriptedRunner):
        async def invoke(self, **call):
            if not late:
                await _stop(scenario)
            return await super().invoke(**call)

    append = SqlRecordStore.append

    async def stopped_meanwhile(self, **row):
        key = await append(self, **row)
        if late and row.get("is_nora"):
            await _stop(scenario)
        return key

    monkeypatch.setattr(SqlRecordStore, "append", stopped_meanwhile)
    runner = StopsFirst((("message_send", {"text": "Generated reminder"}),))
    poller, sender, services = setup(scenario, runner)
    await poller.poll()

    [result] = runner.results
    assert result["status"] == "held_for_review" and "stopped the matter" in result["note"]
    assert sender.sent == [] and await _rows(scenario.engine, NORA_ACT) == {}
    rows = (await _rows(scenario.engine, MESSAGES)).values()
    assert [row["delivery_status"] for row in rows if row["is_nora"]] == ["withheld"] * late
    counted = services.metrics.snapshot()
    assert not [key for key in counted if key[0] == "nora_silent_failures_total"]
    assert not [key for key in counted if key[0] == "nora_replies_total"]
    silences = [row["silence_reason"]
                for row in (await _rows(scenario.engine, NORA_PASS_OUTPUT)).values()
                if row["output_kind"] == "silence"]
    assert silences == [STOPPED]
    async with scenario.engine.connect() as conn:
        [deed] = (await conn.execute(sa.select(GRAPH_DEED))).mappings()
    assert (deed["outcome"], deed["needs_answer"]) == ("silent", False)
