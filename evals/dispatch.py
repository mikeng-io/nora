"""Expectation dispatch: each row measured against its own stimulus, checks before the judge."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace

from evals import checks
from evals.case import Expectation
from evals.judge import CanonicalJudge, JudgeResult
from evals.outcome import PASS
from evals.projection_schema import Projection
from evals.rubrics import Rubric, rubric_for
from nora.subject.url_world import UrlWorld

_CHECKS: Mapping[str, Callable[..., checks.CheckResult]] = {
    "outcome": checks.outcome,
    "tools": checks.tools,
}


@dataclass(frozen=True, slots=True)
class Measured:
    """One stimulus's projection and the semantic instant it settled at."""

    projection: Projection
    now_ms: int


def whole_trial(measured: Sequence[Measured]) -> Projection:
    """Every stimulus's `did` and `happened`, for the roll-up's execution and world rules.

    The last stimulus stays the current one. No check or judge reads this view.
    """
    return replace(
        measured[-1].projection,
        did=tuple(item for row in measured for item in row.projection.did),
        happened=tuple(item for row in measured for item in row.projection.happened),
    )


async def dispatch(
    expect: Sequence[Expectation], measured: Mapping[str, Measured],
    judge: CanonicalJudge, rubrics: Mapping[str, Rubric],
    *, url_world: UrlWorld,
) -> tuple[tuple[checks.CheckResult, ...], tuple[JudgeResult, ...]]:
    """Run the check rows, then the judge rows whose stimulus had no failing check.

    A judge row runs on any projection whose checks did not fail, a typed
    silence included. A tool error in `did` is evidence for either, never an
    error here.
    """
    results = []
    unmet: set[str] = set()
    ownership_checks: set[str] = set()
    for row in expect:
        if row.check is None:
            continue
        at = measured[row.at]
        if row.check == "fetched":
            result = checks.fetched(at.projection, row.spec, url_world)
            if row.spec.get("only_declared", url_world.owns_urls):
                ownership_checks.add(row.at)
        else:
            result = _CHECKS[row.check](at.projection, row.spec, semantic_now_ms=at.now_ms)
        results.append(result)
        if result.verdict != PASS:
            unmet.add(row.at)
    if url_world.owns_urls:
        for stimulus, at in measured.items():
            if stimulus not in ownership_checks:
                result = checks.fetched(at.projection, {}, url_world)
                results.append(result)
                if result.verdict != PASS:
                    unmet.add(stimulus)
    judged = []
    for row in expect:
        if row.judge is None or row.at in unmet:
            continue
        rubric = rubric_for(rubrics, row.judge)
        criterion = rubric.text if row.note is None else f"{rubric.text}\n\n{row.note}"
        judged.append(await judge.judge(criterion, measured[row.at].projection))
    return tuple(results), tuple(judged)
