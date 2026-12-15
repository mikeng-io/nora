"""Reduce the measured expectations of one trial to its behaviour verdict."""

from collections.abc import Iterable

from evals.checks import CheckResult
from evals.judge import JudgeResult
from evals.outcome import ERROR, FAIL, PASS, UNKNOWN
from evals.projection import WORLD_UNAVAILABLE
from evals.projection_schema import EvidenceItem, Projection


def execution_error(item: EvidenceItem) -> bool:
    fields = dict(item.fields)
    return fields.get("type") in {"model", "call_lifecycle"} and fields.get("status") == "error"


def unresolved_world_response(item: EvidenceItem) -> bool:
    return (item.citation.startswith("bnd:") and item.text == WORLD_UNAVAILABLE
            and dict(item.fields).get("delivery_only") != "true")


def roll_up(
    projection: Projection | None,
    checks: Iterable[CheckResult],
    judged: Iterable[JudgeResult],
    *,
    call_error: bool = False,
    window: bool = False,
) -> str:
    """Apply the ordered ERROR, unavailable, FAIL, UNKNOWN and PASS rules. A replay window
    has no live world, so there a world gap alone does not decide the trial; a judge that
    needs the missing answer still says cannot_tell."""
    deterministic, semantic = tuple(checks), tuple(judged)
    if (projection is None or call_error
            or any(result.verdict not in {PASS, FAIL, UNKNOWN} for result in deterministic)
            or any(result.error or result.verdict not in {"met", "not_met", "cannot_tell"}
                   for result in semantic)
            or any(execution_error(item) for item in projection.did)):
        return ERROR
    explained = {attempt for result in deterministic if result.verdict == FAIL
                 for attempt in result.explained_unavailable}
    if not window and any(unresolved_world_response(item)
           and dict(item.fields).get("fetch_attempt") not in explained
           for item in projection.happened):
        return UNKNOWN
    if (any(result.verdict == FAIL for result in deterministic)
            or any(result.verdict == "not_met" for result in semantic)):
        return FAIL
    if (any(result.verdict == UNKNOWN for result in deterministic)
            or any(result.verdict == "cannot_tell" for result in semantic)):
        return UNKNOWN
    return PASS
