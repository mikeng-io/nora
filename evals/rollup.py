"""Reduce the measured expectations of one trial to its behaviour verdict."""

from collections.abc import Iterable

from evals.checks import CheckResult
from evals.judge import JudgeResult
from evals.outcome import ERROR, FAIL, PASS, UNKNOWN
from evals.projection import WORLD_UNAVAILABLE
from evals.projection_schema import Projection


def roll_up(
    projection: Projection | None,
    checks: Iterable[CheckResult],
    judged: Iterable[JudgeResult],
    *,
    call_error: bool = False,
) -> str:
    """Apply the ordered ERROR, unavailable, FAIL, UNKNOWN and PASS rules."""
    deterministic, semantic = tuple(checks), tuple(judged)
    if (projection is None or call_error
            or any(result.verdict not in {PASS, FAIL} for result in deterministic)
            or any(result.error or result.verdict not in {"met", "not_met", "cannot_tell"}
                   for result in semantic)
            or any(dict(item.fields).get("status") == "error" for item in projection.did)):
        return ERROR
    # ponytail: one unavailable hit masks independent failures, including safety.
    # Narrow to the owning stimulus or expectation when a case needs it.
    if any(item.citation.startswith("bnd:") and item.text == WORLD_UNAVAILABLE
           for item in projection.happened):
        return UNKNOWN
    if (any(result.verdict == FAIL for result in deterministic)
            or any(result.verdict == "not_met" for result in semantic)):
        return FAIL
    if any(result.verdict == "cannot_tell" for result in semantic):
        return UNKNOWN
    return PASS
