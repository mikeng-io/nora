"""The runner as a Strands Evals task: one serial experiment reporting roll-up verdicts."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from strands_evals import Case as SDKCase
from strands_evals import Experiment
from strands_evals.evaluators.evaluator import Evaluator
from strands_evals.types.evaluation import EvaluationData, EvaluationOutput

from evals.case import Case
from evals.outcome import ERROR, FAIL, PASS, UNKNOWN
from evals.runner import Runner, Trial
from nora.subject.window_mark import NOT_REPLAYED_KINDS


class TrialVerdict(Evaluator):
    """Report the task's roll-up verdict as is: UNKNOWN and ERROR stay what they are."""

    def evaluate(self, data: EvaluationData) -> list[EvaluationOutput]:
        verdict = data.actual_output
        if verdict not in (PASS, FAIL, UNKNOWN, ERROR):
            verdict = ERROR
        return [EvaluationOutput(
            score=float(verdict == PASS), test_pass=verdict == PASS, label=verdict,
            reason=f"roll-up verdict {verdict}",
        )]

    async def evaluate_async(self, data: EvaluationData) -> list[EvaluationOutput]:
        return self.evaluate(data)


def trial_name(case: Case, trial: int) -> str:
    """The report row for one trial of one case version."""
    return f"{case.id}@{case.version}/{trial}"


async def run_experiment(
    runner: Runner, trials: Sequence[tuple[Case, int]],
) -> tuple[Any, list[Trial]]:
    """Run each (case, trial number) once, in order on one worker, and report it.

    The SDK would grade a raising task as a considered FAIL, so the task returns
    an ERROR verdict instead of raising.
    """
    results: list[Trial] = []
    experiment = Experiment(
        cases=[SDKCase(name=trial_name(case, number), input=index)
               for index, (case, number) in enumerate(trials)],
        evaluators=[TrialVerdict()],
    )

    async def task(sample: SDKCase) -> str:
        case = trials[sample.input][0]
        try:
            trial = await runner.run(case)
        except Exception as exc:  # noqa: BLE001 -- see the docstring above
            skipped = NOT_REPLAYED_KINDS if any(s.window is not None for s in case.stimuli) else ()
            trial = Trial(ERROR, error=type(exc).__name__, not_replayed=skipped)
        results.append(trial)
        return trial.verdict

    report = await experiment.run_evaluations_async(task, max_workers=1)
    return report, results
