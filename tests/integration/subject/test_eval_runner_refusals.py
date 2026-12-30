"""Every refusal before a subject exists is an ERROR trial, never a skip or a guess."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from typing import cast

import pytest
from opentelemetry import trace

from evals.case import Seed
from evals.outcome import ERROR
from nora.domain.run_budget import RunBudget
from nora.infra.sql.engine import create_sql_engine
from nora.subject.effects import EffectScope, effect_boundary
from nora.subject.eval_evidence import EvidenceError
from tests.integration.subject.eval_runner_support import (
    GeneratedModel,
    case,
    check,
    evidence_run,
    judged,
    runner,
    say,
)

SOURCE = "postgresql://127.0.0.1:1/never-opened"
ASK = (say("ask"),)
DELIVERED = (check("ask", "outcome", **{"is": "delivered"}),)


def _runner(tmp_path, **kwargs):
    return runner(SOURCE, "never-cloned", GeneratedModel(), tmp_path, **kwargs)


@pytest.mark.parametrize(("row", "cause"), [
    (replace(case(ASK, DELIVERED, seed=Seed()), counterfactual=None),
     "seed requires counterfactual"),
    (case(ASK, DELIVERED, seed=cast(Seed, {"computer_tasks": []})), "invalid case seed"),
], ids=["no-counterfactual", "unknown-kind"])
async def test_an_invalid_seed_is_an_error_before_the_first_stimulus(tmp_path, row, cause):
    with evidence_run(tmp_path) as evidence:
        trial = await _runner(tmp_path).run(row)
        events = evidence.since((0, 0))
    assert (trial.verdict, trial.error) == (ERROR, f"EvidenceError: {cause}")
    assert any(event["kind"] == "case_started" for event in events)
    assert all(event["kind"] != "stimulus.started" for event in events)


async def test_a_judge_row_naming_an_unknown_rubric_is_an_error(tmp_path):
    with evidence_run(tmp_path):
        trial = await _runner(tmp_path).run(case(ASK, (judged("ask", "no-such-rubric"),)))
    assert (trial.verdict, trial.error) == (ERROR, "ValueError")


async def test_a_registry_naming_an_unknown_gate_is_an_error(tmp_path):
    with evidence_run(tmp_path):
        trial = await _runner(tmp_path, gates="[controls, generated-family]").run(
            case(ASK, (judged("ask"),)))
    assert (trial.verdict, trial.error) == (ERROR, "ValueError")


async def test_an_exhausted_budget_makes_every_remaining_trial_an_error(tmp_path):
    spent = RunBudget(max_requests=0, max_output_tokens=1000)
    run = _runner(tmp_path, budget=spent)
    with evidence_run(tmp_path):
        first = await run.run(case(ASK, DELIVERED))
        second = await run.run(case(ASK, DELIVERED, name="second"))
    assert spent.spent is not None
    assert [trial.verdict for trial in (first, second)] == [ERROR, ERROR]
    causes = [(trial.error or "").split(":")[0] for trial in (first, second)]
    assert causes == ["RunBudgetError", "RunBudgetError"]


async def test_a_trial_without_a_capturing_evidence_run_is_an_error(tmp_path):
    trial = await _runner(tmp_path).run(case(ASK, DELIVERED))
    assert (trial.verdict, trial.error) == (ERROR, "no evidence run is capturing")


async def test_managed_identity_is_a_named_error_before_restore(tmp_path):
    with evidence_run(tmp_path):
        trial = await _runner(tmp_path, overrides={"identity.backend": "managed"}).run(
            case(ASK, DELIVERED))
    assert (trial.verdict, trial.error) == (
        ERROR, "EvidenceError: cutover registration: identity.backend=managed is unsupported")


@pytest.mark.parametrize("rubric", ["generated-rubric"])
async def test_the_refusals_do_not_fire_on_a_valid_case(tmp_path, rubric):
    """Control: the same runner passes the guards and fails only at the unreachable source."""
    with evidence_run(tmp_path):
        trial = await _runner(tmp_path).run(case(ASK, (*DELIVERED, judged("ask", rubric))))
    assert trial.verdict == ERROR
    assert trial.error is not None and "seed" not in trial.error and "RunBudget" not in trial.error
    assert trial.error != "ValueError"


async def _settled_stimulus(evidence, tracer, *, settle: bool):
    """A stimulus whose work settled while one of its spans is still open."""
    with tracer.start_as_current_span("eval.stimulus") as root:
        evidence.record("stimulus.started", stimulus_id="ask", input={"text": "x"}, at_ms=1)
        if settle:
            evidence.record("stimulus.settled", stimulus_id="ask", state="delivered", at_ms=2,
                            receipt={"event": "generated"}, text="generated reply")
        attempt = tracer.start_span("generated-attempt")
    return root, attempt


async def test_a_stimulus_is_projected_once_its_open_span_finishes(clean_pg_url, tmp_path):
    engine = create_sql_engine(clean_pg_url)
    try:
        run = _runner(tmp_path, wait_seconds=5)
        tracer = trace.get_tracer("generated")
        with evidence_run(tmp_path) as evidence:
            cursor, boundary = evidence.cursor(), await effect_boundary(engine)
            root, attempt = await _settled_stimulus(evidence, tracer, settle=True)
            projecting = asyncio.create_task(run._project(
                SimpleNamespace(engine=engine), cursor, root.get_span_context(), boundary,
                EffectScope("generated-unit", (("signal", "generated-room"),), ()), (), {},
                seconds=5, read_by_judge=True))
            await asyncio.sleep(0.3)
            assert not projecting.done()
            attempt.end()
            projection = await projecting
        assert projection.final.text == "generated reply"
    finally:
        await engine.dispose()


async def test_only_an_unfinished_span_is_waited_for(clean_pg_url, tmp_path):
    engine = create_sql_engine(clean_pg_url)
    try:
        run = _runner(tmp_path, wait_seconds=5)
        with evidence_run(tmp_path) as evidence:
            cursor, boundary = evidence.cursor(), await effect_boundary(engine)
            root, attempt = await _settled_stimulus(evidence, trace.get_tracer("generated"),
                                                    settle=False)
            attempt.end()
            with pytest.raises(EvidenceError, match="stimulus unsettled"):
                await asyncio.wait_for(run._project(
                    SimpleNamespace(engine=engine), cursor, root.get_span_context(), boundary,
                    EffectScope("generated-unit", (("signal", "generated-room"),), ()), (), {},
                    seconds=5, read_by_judge=True),
                    timeout=2)
    finally:
        await engine.dispose()


async def test_the_presence_situation_fact_names_the_room_and_leaves_the_turn_to_the_projection(
    example_config,
):
    from datetime import UTC, datetime

    from evals.runner import _facts
    from tests.integration.subject.eval_runner_support import POLICY, ROOM

    subject = SimpleNamespace(room=ROOM, cfg=example_config)
    cut = datetime.fromtimestamp(1, UTC)
    row = case(ASK, DELIVERED, facts={"presence_situation": True})
    (fact,) = await _facts(row, subject, cut, POLICY)
    assert fact.citation == "db:situation"
    assert "Connections right now: Signal up and working." in fact.text
    assert "Her own public handles: @generated-self on Signal;" in fact.text
    assert "SHOWN" not in fact.text and "Tools she executed" not in fact.text
    assert await _facts(case(ASK, DELIVERED, facts={"presence_situation": False}),
                        subject, cut, POLICY) == ()


@pytest.mark.parametrize("facts", [{"generated_resolver": True}, {"presence_situation": "yes"}])
async def test_an_unknown_resolver_or_a_malformed_declaration_is_refused(facts):
    from datetime import UTC, datetime

    from evals.runner import _facts
    from tests.integration.subject.eval_runner_support import POLICY, ROOM

    with pytest.raises(ValueError):
        await _facts(case(ASK, DELIVERED, facts=facts), SimpleNamespace(room=ROOM),
                     datetime.fromtimestamp(1, UTC), POLICY)
