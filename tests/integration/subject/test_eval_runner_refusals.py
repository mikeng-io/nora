"""Every refusal before a subject exists is an ERROR trial, never a skip or a guess."""

from __future__ import annotations

import pytest

from evals.outcome import ERROR
from nora.domain.run_budget import RunBudget
from tests.integration.subject.eval_runner_support import (
    GeneratedModel,
    case,
    check,
    evidence_run,
    judged,
    runner,
    say,
)

SOURCE = "postgresql://generated/never-opened"
ASK = (say("ask"),)
DELIVERED = (check("ask", "outcome", **{"is": "delivered"}),)


def _runner(tmp_path, **kwargs):
    return runner(SOURCE, "never-cloned", GeneratedModel(), tmp_path, **kwargs)


async def test_a_seeded_case_is_an_error_because_seed_execution_is_unavailable(tmp_path):
    with evidence_run(tmp_path):
        trial = await _runner(tmp_path).run(case(ASK, DELIVERED, seed={"notes": []}))
    assert (trial.verdict, trial.error) == (
        ERROR, "EvidenceError: case seed execution is unavailable")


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


@pytest.mark.parametrize("rubric", ["generated-rubric"])
async def test_the_refusals_do_not_fire_on_a_valid_case(tmp_path, rubric):
    """Control: the same runner passes the guards and fails only at the unreachable source."""
    with evidence_run(tmp_path):
        trial = await _runner(tmp_path).run(case(ASK, (*DELIVERED, judged("ask", rubric))))
    assert trial.verdict == ERROR
    assert trial.error is not None and "seed" not in trial.error and "RunBudget" not in trial.error
    assert trial.error != "ValueError"
