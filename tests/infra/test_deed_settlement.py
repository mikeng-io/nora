"""Deeds stay honest through crashes, late results and the answers that settle them."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.domain.graph_stimuli import GraphStimulus
from nora.infra.sql.cognitive_graph_schema import GRAPH_DEED, INTENTION
from nora.memory import (
    ActAuthority,
    ActEnvelope,
    Outcome,
    WakeClaim,
    WakeClosed,
    act_pass,
    record_pass_handoff_note,
    record_pass_started_by,
    remember_deed_revision,
    seed_pass_shown,
    settle_pass,
)
from nora.memory.adapters.act_store import LostRecords, queue_recovery, recover_pass_stimuli
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.memory.adapters.query_engine_load import _answered_revision
from nora.memory.adapters.tools.intentions import submit_operations
from nora.memory.adapters.tools.wake import _parse_wake_commit
from nora.memory.app.act_scope import graph_handles
from nora.memory.domain.acts import Act, ActIdentity
from nora.obs.metrics import Metrics
from tests.builders import HONG_KONG
from tests.infra.test_deeds import (
    _all_deeds,
    _assemble_called,
    _claims_store,
    _deed_stimuli,
    _pass_authority,
)
from tests.infra.test_item_registration import _registration
from tests.infra.test_pass_leftovers import CONTEXT, tool_use, wiring
from tests.infra.test_proactive_claims import claim_rows
from tests.infra.test_retrieval_scope import AT, PERSON, ROOM, UNIT, write_edge
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_wake_claims import GROUP, POLICY
from tests.infra.test_wake_runner import ScriptedTurn, WakeModel, observation, runner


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
    intake = SqlMemoryIntake(scenario.engine, _registration(), scenario.graph, zone=HONG_KONG)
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
        await recover_pass_stimuli(conn, AT + timedelta(days=1), UNIT)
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
    wake = await _claims_store(scenario).claim(GROUP, AT + timedelta(minutes=5), POLICY)
    assert wake is not None
    wake_ctx = replace(
        CONTEXT, room=None, occasion="wake", writer="reflection", pass_id=wake.pass_id,
        trace="trace-answer",
    )
    await scenario.graph.create(INTENTION, {
        "id": "wake-wrote", "unit": UNIT, "kind": "intention", "basis": "committed",
        "state": "open", "exposure": "internal", "writer": "reflection", "asserted_at": AT,
        "form": "achieve", "owner": "nora", "owed_to": "nora", "content": "Follow up",
        "delivery_mode": "when_it_comes_up", "done_when_form": "predicate",
        "done_when": {"kind": "x"}, "pass": wake.pass_id, "occasion": "wake",
    })

    async def answer(written: str) -> str:
        [result] = (await submit_operations(
            [{"op": "answer_deed", "deed": handles[deed_id], "revision": 1,
              "written": [handles[written]]}],
            services.admission, Metrics(), "graph_commit", _parse_wake_commit,
        ))["operations"]
        return result.get("reason", result["status"])

    with act_pass(ActAuthority(UNIT, pass_context=wake_ctx), envelope):
        shown = {deed_id, "answer-shown", "wake-wrote"}
        seed_pass_shown(shown)
        handles = graph_handles(shown)
        assert await answer(deed_id) == "not_written_here"
        assert await answer("answer-shown") == "not_written_here"
        assert await answer("wake-wrote") == "admitted"


async def test_a_deed_asks_only_the_wake_that_took_it_up_for_an_answer(scenario):
    _, store = wiring(scenario, clock=lambda: AT)
    with act_pass(_pass_authority("pass-marked"), ActEnvelope(store)):
        await record_pass_handoff_note("Check the job")
        await settle_pass()
    [deed] = await _all_deeds(scenario)
    await scenario.item("other-news", body="Dinner was good.")
    owed = GraphStimulus(
        UNIT, "leftovers", deed["graph_id"], AT, "graph_deed", f"signal:{ROOM}", PERSON)

    async def told(stimulus, *calls):
        model = WakeModel([ScriptedTurn(tool_calls=list(calls))] if calls else [])
        outcome = await runner(scenario, model).run(
            WakeClaim(GROUP, (stimulus,), AT + timedelta(minutes=1), "wake:marked"))
        assert "Check the job" in model.prompt()
        return "Needs answer" in model.prompt(), outcome

    assert await told(owed) == (True, WakeClosed())
    answer = {"op": "answer_deed", "deed": deed["graph_id"], "revision": 1,
              "dismissal_reason": "Handled."}
    assert await told(observation("other-news"), ("graph_commit", {"operations": [answer]})) == (
        False, WakeClosed())


async def test_an_answer_closes_only_what_its_own_wake_was_shown(scenario):
    services, store = wiring(scenario, clock=lambda: AT)
    envelope = ActEnvelope(store)
    auth = _pass_authority("pass-split")
    job_act = Act(ActIdentity("subagent.launch", "pass-split", 0), "delegation", "job", auth,
                  "unknown")
    with act_pass(auth, envelope):
        assert await store.reserve(job_act)
        await store.observe(job_act, Outcome("uncertain", {"status": "started"}))
        await record_pass_handoff_note("Check the job")
        await settle_pass()
    [deed] = await _all_deeds(scenario)
    deed_id = deed["graph_id"]
    claims = _claims_store(scenario)

    async def answer(context, revision: int, shown: int = 1) -> str:
        with act_pass(ActAuthority(UNIT, pass_context=context), envelope):
            seed_pass_shown({deed_id})
            remember_deed_revision(deed_id, shown)
            answered = await submit_operations(
                [{"op": "answer_deed", "deed": graph_handles({deed_id})[deed_id],
                  "revision": revision, "dismissal_reason": "Handled."}],
                services.admission, Metrics(), "graph_commit", _parse_wake_commit,
            )
            [result] = answered["operations"]
            if result.get("reason") == "no_answer_due":  # Nothing is left to repair.
                assert (answered["status"], result["status"]) == ("ok", "unneeded")
            return result.get("reason", result["status"])

    def wake_context(pass_id: str):
        return replace(CONTEXT, room=None, occasion="wake", writer="reflection",
                       pass_id=pass_id, trace="trace-split")

    # A wake that never claimed the deed was never shown what it owes: nothing is left to do.
    assert await answer(wake_context("wake:unclaimed"), 1) == "no_answer_due"
    first = await claims.claim(GROUP, AT + timedelta(minutes=5), POLICY)
    assert first is not None
    # The job finishes while the first wake works: it cannot answer what it was not shown.
    await store.observe(job_act, Outcome("done", {"summary": "Job done"}))
    assert await answer(wake_context(first.pass_id), 2) == "invalid_field"
    # Read again it shows revision 2, but not the job's report: answering it closes only
    # the note this wake claimed.
    assert await answer(wake_context(first.pass_id), 2, shown=2) == "admitted"
    await claims.settle(first, WakeClosed(), AT + timedelta(minutes=6))

    # The next read shows the job's outcome still owed, and the answered note no longer.
    assembled = await _assemble_called(
        scenario, "after-split", "Checking status", AT + timedelta(minutes=7),
    )
    standing = next(b for b in assembled.blocks if b.name == "intentions_and_situations")
    assert "Needs answer" in standing.render() and "Answered" not in standing.render()
    assert "Check the job" not in standing.render()

    # The job's outcome is still owed to the wake that is shown it.
    second = await claims.claim(GROUP, AT + timedelta(minutes=7), POLICY)
    assert second is not None and {s.kind for s in second.stimuli} == {"job_outcome"}
    await claims.settle(second, WakeClosed(), AT + timedelta(minutes=8))
    states = {row["kind"]: row["state"] for row in await claim_rows(scenario)}
    assert states == {"leftovers": "closed", "job_outcome": "released"}


@pytest.mark.parametrize(("needs_answer", "covered", "answered"), [
    (True, {1}, 1),  # the note is answered, the job's outcome still owed
    (True, {2}, 0),  # the job's outcome is answered, the note still owed and shown
    (True, {1, 2}, 2),
    (False, {2}, 2),  # nothing was owed at revision 1
])
def test_a_deed_reads_answered_only_through_revisions_every_answer_covered(
    needs_answer, covered, answered,
):
    image = {"revision": 2, "needs_answer": needs_answer}
    assert _answered_revision(image, covered) == answered


async def test_a_recovered_deed_that_stored_nothing_else_keeps_its_cause(scenario):
    await scenario.graph.create(INTENTION, {
        "id": "served", "unit": UNIT, "kind": "intention", "basis": "committed", "state": "open",
        "exposure": "internal", "writer": "fixture", "asserted_at": AT, "form": "achieve",
        "owner": "nora", "owed_to": "nora", "content": "Look into it",
        "delivery_mode": "when_it_comes_up", "done_when_form": "predicate",
        "done_when": {"kind": "x"},
    })
    await scenario.item("evidence-msg", body="Why it matters", at=AT + timedelta(seconds=1))
    await write_edge(scenario, "served", "evidence-msg", "cites")
    # A proactive pass lost its only record and every marker write; only settlement held on.
    async with scenario.engine.begin() as conn:
        await queue_recovery(conn, UNIT, "pass-orphan", True, AT, LostRecords(1, ROOM, "served"))
        await recover_pass_stimuli(conn, AT + timedelta(minutes=1), None)
    [deed] = await _all_deeds(scenario)
    assert (deed["incomplete"], deed["intention_id"], deed["origin_room"]) == (
        True, "served", ROOM,
    )

    async def withheld() -> bool:
        async with scenario.engine.connect() as conn:
            return await conn.scalar(sa.select(sa.func.nora_deed_revoked(
                GRAPH_DEED.c.unit, GRAPH_DEED.c.started_by, GRAPH_DEED.c.intention_id,
                sa.func.to_jsonb(GRAPH_DEED.c["items"]),
            )))

    assert not await withheld()
    intake = SqlMemoryIntake(scenario.engine, _registration(), scenario.graph, zone=HONG_KONG)
    await intake.forget(unit=UNIT, author=PERSON, targets=("evidence-msg",), at=AT)
    assert await withheld()
