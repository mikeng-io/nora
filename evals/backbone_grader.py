"""Grader and result-state helpers shared by `evals.backbone`."""

from __future__ import annotations

from typing import Any

from strands_evals.evaluators.evaluator import Evaluator
from strands_evals.types.evaluation import EnvironmentState, EvaluationData, EvaluationOutput

from evals.measurement import PROTOCOL, Measurement
from evals.outcome import ERROR, FAIL, PASS

NORA_ERROR = "nora.error"
NORA_EFFECTS = "nora.effects"
NORA_TOKEN = "nora.outcome_token"  # noqa: S105 — an outcome token, not a credential
NORA_SAID = "nora.said_count"
NORA_DELIVERY = "nora.delivery"
NORA_ADMITTED = "nora.admitted"
NORA_BLOCKS_EMPTY = "nora.blocks_empty"
NORA_TOOLS = "nora.tools_called"
NORA_TOOL_RESULTS = "nora.tool_results"
NORA_TOOL_INPUTS = "nora.tool_inputs"
NORA_REACTIONS = "nora.reaction_receipts"
NORA_SHOWN_NOW = "nora.shown_now"
NORA_SHOWN_WHERE = "nora.shown_where"
NORA_TRANSPORT = "nora.transport_held"
NORA_MODE = "nora.mode"
NORA_BEHAVIOR = "nora.behavior"
NORA_JUDGED = "nora.judged"
NORA_JUDGED_WHY = "nora.judged_why"


def state_of(data: EvaluationData, name: str) -> Any:
    """One named value off `actual_environment_state`, or `None`."""
    for entry in data.actual_environment_state or ():
        if entry.name == name:
            return entry.state
    return None


def scrub(text: str, secret: str) -> str:
    """Replace `secret` (e.g. a DSN) with `<dsn>` before text leaves the task."""
    return text.replace(secret, "<dsn>") if secret else text


class MeetsGrader(Evaluator):
    """Reconstruct the recorded Outcome and grade it with the shared expectation rules."""

    def evaluate(self, data: EvaluationData) -> list[EvaluationOutput]:
        from evals.rebuilt.domain import Outcome

        error = state_of(data, NORA_ERROR)
        expect = (data.metadata or {}).get("expect", "either")
        said = ("said",) if (state_of(data, NORA_SAID) or 0) else ()
        outcome = Outcome(
            admitted=state_of(data, NORA_ADMITTED),
            said=said,
            reactions=tuple(state_of(data, NORA_REACTIONS) or ()),
            judged=state_of(data, NORA_JUDGED) or "",
            error=error or None,
        )
        verdict = outcome.meets(expect)
        why = state_of(data, NORA_JUDGED_WHY) or ""
        why = f" — judge: {why}" if why else ""
        if verdict is None:
            reason = (
                f"the case did not run: {error}"
                if error
                else f"ungradable: judged={outcome.judged!r}, expect={expect!r}"
            )
            return [self._out(ERROR, 0.0, reason + why)]
        return [
            self._out(PASS, 1.0, f"met expect={expect!r}{why}")
            if verdict
            else self._out(FAIL, 0.0, f"did not meet expect={expect!r}{why}")
        ]

    async def evaluate_async(self, data: EvaluationData) -> list[EvaluationOutput]:
        return self.evaluate(data)

    @staticmethod
    def _out(verdict: str, score: float, reason: str) -> EvaluationOutput:
        return EvaluationOutput(
            score=score,
            test_pass=(verdict == PASS),
            reason=reason,
            label=verdict,
        )


def _measured_result(result: dict[str, Any], measurement: Measurement) -> dict[str, Any]:
    """Stamp the bound measurement's claim onto the draw's native state."""
    states = {e.name: e.state for e in result.get("environment_state", [])}
    stamped = [
        EnvironmentState(name=NORA_MODE, state=measurement.mode),
        EnvironmentState(
            name=NORA_BEHAVIOR,
            state=measurement.per_draw(
                error=states.get(NORA_ERROR),
                judged=states.get(NORA_JUDGED),
            ),
        ),
    ]
    return {**result, "environment_state": [*result.get("environment_state", []), *stamped]}


def retain_report(
    evidence: Any,
    corpus: str,
    report: Any,
    *,
    experiment: Any = None,
    coverage: dict[str, Any] | None = None,
    measurement: Measurement = PROTOCOL,
) -> dict[str, Any]:
    """Retain the SDK report beside expected-row accounting and the three result axes."""
    import json

    from evals.accounting import evidence_outcome, reconcile_report, report_outcome

    if coverage is None:
        coverage = (
            reconcile_report(experiment, report)
            if experiment is not None
            else {
                "status": "UNKNOWN",
                "expected": None,
                "observed": None,
                "errors": ["expected manifest unavailable"],
            }
        )
    ev = evidence_outcome(evidence)
    outcome = report_outcome(
        report, coverage, experiment=experiment, evidence=ev, measurement=measurement
    )
    payload = {
        "corpus": corpus,
        "report": report.model_dump(mode="json"),
        "mode": measurement.mode,
        "coverage": coverage,
        "behavior": outcome["behavior"]["status"],
        "outcome": outcome,
    }
    retained = {
        **payload,
        "evidence": {**ev["receipt"], "scope": "validated prefix; run terminal pending"},
    }
    evidence.retain(f"corpus-{corpus}.json", json.dumps(retained, ensure_ascii=False).encode())
    return payload
