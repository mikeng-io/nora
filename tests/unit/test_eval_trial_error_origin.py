"""A trial that fails under a live gateway names where it failed, never what the error said."""

import json

from evals import runner_cli
from evals.runner import Runner
from tests.integration.subject.eval_runner_support import declared_case
from tests.integration.subject.eval_runner_support import inputs_for as inputs_for
from tests.unit.test_eval_runner_cli import _offline_startup_sweep as _offline_startup_sweep
from tests.unit.test_eval_runner_cli import approved, prepare, run


def test_a_failed_trial_logs_its_origin_without_the_message(inputs_for, monkeypatch):
    inputs = inputs_for(declared_case("a", judge=True), k=1)

    class RefusedRunner(Runner):
        async def prepare_moments(self, _case):
            self.model_gateway = object()  # a live gateway: the branch that hides messages

        async def _restore(self, _scenario):
            raise ConnectionError("prompt text that must not reach the log")

    monkeypatch.setattr(runner_cli, "Runner", RefusedRunner)
    assert prepare(inputs) == 0
    approved(inputs)
    run(inputs)

    events = [json.loads(line) for path in inputs.evidence.glob("run-*/run-*/events.jsonl")
              for line in path.read_text().splitlines()]
    [line] = [e["message"] for e in events
              if e.get("kind") == "log" and "trial failed" in e.get("message", "")]
    assert "ConnectionError" in line
    assert "test_eval_trial_error_origin.py:" in line
    assert "prompt text" not in line and "/" not in line.split(" at ", 1)[1]
