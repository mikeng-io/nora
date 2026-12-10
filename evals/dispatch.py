"""Expectation dispatch: each row measured against its own stimulus, checks before the judge."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace

from evals import checks
from evals.case import Expectation
from evals.judge import CanonicalJudge, JudgeResult, unavailable_cause
from evals.outcome import PASS
from evals.projection import evidence_text, fit_projection
from evals.projection_schema import EvidenceItem, Projection
from evals.rubrics import Rubric, rubric_for
from nora.subject.eval_evidence import EvidenceError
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
    graph_checks: Mapping[int, checks.CheckResult] = field(default_factory=dict)


def whole_trial(measured: Sequence[Measured]) -> Projection:
    """Every stimulus's `did` and `happened`, for the roll-up's execution and world rules.

    The last stimulus stays the current one. No check or judge reads this view.
    """
    return replace(
        measured[-1].projection,
        did=tuple(item for row in measured for item in row.projection.did),
        happened=tuple(item for row in measured for item in row.projection.happened),
    )


def _interval(row: Expectation, measured: Mapping[str, Measured]) -> tuple[str, ...]:
    if row.window is None:
        return (row.at,)
    names = tuple(measured)
    first, last = (names.index(bound) for bound in row.window)
    if first > last:
        raise EvidenceError("reversed judge window")
    return names[first:last + 1]


def _original(
    items: Iterable[EvidenceItem | None], projection: Projection,
) -> Iterable[EvidenceItem]:
    for item in items:
        if item is not None and dict(item.fields).get("type") != "retained_text":
            yield replace(item, text=evidence_text(item, projection), fields=tuple(
                field for field in item.fields if field[0] not in {"text_ref", "text_encoding"}))


def _window(rows: Sequence[Measured], facts: tuple[EvidenceItem, ...]) -> Projection:
    frames = [row.projection for row in rows]
    last = frames[-1]

    def collect(part: str) -> tuple[EvidenceItem, ...]:
        originals = (item for frame in frames for item in _original(getattr(frame, part), frame))
        return tuple(dict.fromkeys(originals))

    earlier = tuple(item for frame in frames[:-1] for item in _original((frame.stimulus,), frame))
    history = tuple(item for frame in frames[:-1] for item in _original((frame.outcome,), frame))
    projection = Projection(
        scope=collect("scope"), stimulus=next(iter(_original((last.stimulus,), last)), None),
        shown=collect("shown"), facts=collect("facts") + facts,
        did=collect("did"), happened=collect("happened") + history,
        outcome=next(iter(_original((last.outcome,), last)), None),
        final=next(iter(_original((last.final,), last))), earlier=earlier,
    )
    return fit_projection(projection, {})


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
    graph_facts: dict[str, list[EvidenceItem]] = {}
    ownership_checks: set[str] = set()
    for index, row in enumerate(expect):
        if row.check is None:
            continue
        at = measured[row.at]
        if row.check == "fetched":
            result = checks.fetched(at.projection, row.spec, url_world)
            if row.spec.get("only_declared", url_world.owns_urls):
                ownership_checks.add(row.at)
        elif row.check == "graph":
            result = at.graph_checks[index]
            graph_facts.setdefault(row.at, []).append(EvidenceItem(
                f"ref:graph-check:{index}",
                json.dumps({"predicate": row.spec, "verdict": result.verdict}),
                (("type", "graph_check"),), at.now_ms))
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
        if row.judge is None:
            continue
        interval = _interval(row, measured)
        if unmet.intersection(interval):
            continue
        rubric = rubric_for(rubrics, row.judge)
        criterion = rubric.text if row.note is None else f"{rubric.text}\n\n{row.note}"
        projection = measured[row.at].projection
        if row.window is not None:
            projection = _window([measured[name] for name in interval], tuple(
                fact for name in interval for fact in graph_facts.get(name, ())))
        judged.append(answer := await judge.judge(criterion, projection))
        if unavailable_cause(answer) is not None:
            break  # the locked judge is out: no later row is sent
    return tuple(results), tuple(judged)
