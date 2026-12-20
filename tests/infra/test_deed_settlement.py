"""Deeds stay honest through crashes, late results and the answers that settle them."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

from nora.infra.sql.cognitive_graph_schema import INTENTION
from nora.memory import (
    ActAuthority,
    ActEnvelope,
    Outcome,
    act_pass,
    record_pass_handoff_note,
    record_pass_started_by,
    seed_pass_shown,
    settle_pass,
)
from nora.memory.adapters.act_store import recover_pass_stimuli
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.memory.adapters.tools.intentions import submit_operations
from nora.memory.adapters.tools.wake import _parse_wake_commit
from nora.memory.app.act_scope import graph_handles
from nora.memory.domain.acts import Act, ActIdentity
from nora.obs.metrics import Metrics
from tests.infra.test_deeds import _all_deeds, _deed_stimuli, _pass_authority
from tests.infra.test_item_registration import _registration
from tests.infra.test_pass_leftovers import CONTEXT, tool_use, wiring
from tests.infra.test_retrieval_scope import AT, PERSON, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario


async def test_a_late_result_never_brings_back_a_deed_whose_folded_row_was_forgotten(scenario):
    _, store = wiring(scenario, clock=lambda: AT)
    envelope = ActEnvelope(store)
    auth = _pass_authority("pass-forget-job")
    job_act = Act(ActIdentity("subagent.launch", "pass-forget-job", 0), "delegation", "job", auth,
                  "unknown")
    with act_pass(auth, envelope):
        await envelope.record_tool(auth, 0, tool_use("web_search"), "ok", {}, native=True)
        assert await store.reserve(job_act)
        await store.observe(job_act, Outcome("uncertain", {"status": "started"}))
        await settle_pass()
    [deed] = await _all_deeds(scenario)
    receipt = next(item for item in deed["items"] if item not in (deed["started_by"],))
    intake = SqlMemoryIntake(scenario.engine, _registration(), scenario.graph)
    await intake.forget(unit=UNIT, author=PERSON, targets=(receipt,), at=AT)
    before = await _deed_stimuli(scenario)

    await store.observe(job_act, Outcome("done", {"summary": "Job done"}))

    [after] = await _all_deeds(scenario)
    assert after["items"] == deed["items"] and after["revision"] == deed["revision"]
    assert await _deed_stimuli(scenario) == before


async def test_a_called_turn_that_crashed_before_any_reply_is_recovered_as_failed(scenario):
    _, store = wiring(scenario, clock=lambda: AT)
    envelope = ActEnvelope(store)
    await scenario.item("crash-trigger", body="Are you there?")
    with act_pass(_pass_authority("pass-crashed"), envelope):
        await record_pass_started_by("crash-trigger")
    assert await _all_deeds(scenario) == []
    async with scenario.engine.begin() as conn:
        await recover_pass_stimuli(conn, AT + timedelta(days=1), UNIT, set())
    [deed] = await _all_deeds(scenario)
    assert (deed["outcome"], deed["needs_answer"]) == ("failed", True)


async def test_an_answer_names_only_rows_its_own_wake_wrote(scenario):
    services, store = wiring(scenario, clock=lambda: AT)
    envelope = ActEnvelope(store)
    await scenario.item("answer-shown", body="Something earlier")
    with act_pass(_pass_authority("pass-answered"), envelope):
        await record_pass_handoff_note("Open a follow-up")
        await settle_pass()
    [deed] = await _all_deeds(scenario)
    deed_id = deed["graph_id"]
    wake_ctx = replace(
        CONTEXT, room=None, occasion="wake", writer="reflection",
        pass_id="wake:answer", trace="trace-answer",  # noqa: S106
    )
    await scenario.graph.create(INTENTION, {
        "id": "wake-wrote", "unit": UNIT, "kind": "intention", "basis": "committed",
        "state": "open", "exposure": "internal", "writer": "reflection", "asserted_at": AT,
        "form": "achieve", "owner": "nora", "owed_to": "nora", "content": "Follow up",
        "delivery_mode": "when_it_comes_up", "done_when_form": "predicate",
        "done_when": {"kind": "x"}, "pass": "wake:answer", "occasion": "wake",
    })

    async def answer(written: str) -> str:
        return (await submit_operations(
            [{"op": "answer_deed", "deed": handles[deed_id], "revision": 1,
              "written": [handles[written]]}],
            services.admission, Metrics(), "graph_commit", _parse_wake_commit,
        ))["status"]

    with act_pass(ActAuthority(UNIT, pass_context=wake_ctx), envelope):
        shown = {deed_id, "answer-shown", "wake-wrote"}
        seed_pass_shown(shown)
        handles = graph_handles(shown)
        assert await answer(deed_id) == "refused"
        assert await answer("answer-shown") == "refused"
        assert await answer("wake-wrote") == "ok"
