"""Expectation dispatch: each row measured against its own stimulus, checks before the judge."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace

from evals import checks
from evals.case import Expectation
from evals.judge import CanonicalJudge, JudgeResult, unavailable_cause
from evals.outcome import PASS
from evals.projection import evidence_text, fit_projection, projection_budget
from evals.projection_schema import EvidenceItem, Projection
from evals.rubrics import Rubric, rubric_for
from nora.subject.eval_evidence import EvidenceError, current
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
    is_window: bool = False
    note_facts: Mapping[int, tuple[EvidenceItem, ...]] = field(default_factory=dict)


_READ_ONLY_TOOL_SUFFIXES = ("_read", "_fetch", "_search", "_list", "_query", "_load")
_READ_ONLY_TOOL_NAMES = frozenset({"math_run"})


def is_read_only_tool(name: str) -> bool:
    """True for read-only Nora tools by canonical verb suffix and `math_run`."""
    return name in _READ_ONLY_TOOL_NAMES or name.endswith(_READ_ONLY_TOOL_SUFFIXES)


def _is_model_shown(item: EvidenceItem) -> bool:
    """True for captured model request bodies or fallback model inputs in `shown`."""
    return (
        dict(item.fields).get("type") == "model_request"
        or (item.citation.startswith("sp:") and ":shown:" in item.citation)
    )


def _is_write_or_send_tool(item: EvidenceItem) -> bool:
    """True for tool spans that write or send rather than only reading."""
    fields = dict(item.fields)
    if fields.get("type") != "tool":
        return False
    tool = fields.get("tool", "")
    return bool(tool) and not is_read_only_tool(tool)


def _standing_key(item: EvidenceItem) -> tuple[str, ...] | None:
    """Group key for collapsing standing revisions per conversation."""
    try:
        payload = json.loads(item.text)
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    source = payload.get("source")
    row = payload.get("row")
    if not isinstance(source, str) or not isinstance(row, dict):
        return None
    if source == "row_history" and isinstance(row.get("image"), dict):
        table = str(row.get("table_name") or source)
        record = row["image"]
    else:
        table = source
        record = row
    platform = record.get("platform")
    conversation = record.get("conversation_id")
    if not isinstance(platform, str) or not isinstance(conversation, str):
        return None
    if table in {"standing", "standing_revision"}:
        return ("standing", platform, conversation)
    row_id = record.get("id")
    return (table, platform, conversation, str(row_id)) if row_id is not None else None


def _collapse_standing(items: tuple[EvidenceItem, ...]) -> tuple[EvidenceItem, ...]:
    """Keep only the latest standing revision per conversation, preserving order."""
    latest: dict[tuple[str, ...], int] = {}
    keys: list[tuple[str, ...] | None] = []
    for index, item in enumerate(items):
        key = _standing_key(item) if dict(item.fields).get("type") == "standing" else None
        keys.append(key)
        if key is not None:
            latest[key] = index
    return tuple(
        item for index, item in enumerate(items)
        if (key := keys[index]) is None or latest[key] == index
    )


def window_judge_projection(projection: Projection) -> Projection:
    """Project a window stimulus to room facts, write/send tools, and latest standing."""
    shown = tuple(_original(
        (item for item in projection.shown if not _is_model_shown(item)), projection,
    ))
    did = tuple(_original(
        (item for item in projection.did if _is_write_or_send_tool(item)), projection,
    ))
    happened = _collapse_standing(tuple(_original(projection.happened, projection)))
    return Projection(
        scope=tuple(_original(projection.scope, projection)),
        stimulus=next(iter(_original((projection.stimulus,), projection)), None),
        shown=shown,
        facts=tuple(_original(projection.facts, projection)),
        did=did,
        happened=happened,
        outcome=next(iter(_original((projection.outcome,), projection)), None),
        final=next(iter(_original((projection.final,), projection))),
        earlier=tuple(_original(projection.earlier, projection)),
    )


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


def _window(frames: Sequence[Projection], facts: tuple[EvidenceItem, ...]) -> Projection:
    last = frames[-1]

    def collect(part: str) -> tuple[EvidenceItem, ...]:
        originals = (item for frame in frames for item in _original(getattr(frame, part), frame))
        return tuple(dict.fromkeys(originals))

    earlier = tuple(item for frame in frames[:-1] for item in _original((frame.stimulus,), frame))
    history = tuple(item for frame in frames[:-1] for item in _original((frame.outcome,), frame))
    return Projection(
        scope=collect("scope"), stimulus=next(iter(_original((last.stimulus,), last)), None),
        shown=collect("shown"), facts=collect("facts") + facts,
        did=collect("did"), happened=collect("happened") + history,
        outcome=next(iter(_original((last.outcome,), last)), None),
        final=next(iter(_original((last.final,), last))), earlier=earlier,
    )


async def dispatch(
    expect: Sequence[Expectation], measured: Mapping[str, Measured],
    judge: CanonicalJudge, rubrics: Mapping[str, Rubric],
    *, url_world: UrlWorld,
) -> tuple[tuple[checks.CheckResult, ...], tuple[JudgeResult, ...]]:
    """Run the check rows, then the judge rows whose stimulus had no failing check.

    A judge row runs on any projection whose checks did not fail, a typed silence
    included; a tool error in `did` is evidence for either, never an error here.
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
    for index, row in enumerate(expect):
        if row.judge is None:
            continue
        interval = _interval(row, measured)
        if unmet.intersection(interval):
            continue
        rubric = rubric_for(rubrics, row.judge)
        criterion = rubric.text if row.note is None else f"{rubric.text}\n\n{row.note}"
        budget: int | None = None
        if row.window is not None:
            rows = [measured[name] for name in interval]
            facts = tuple(fact for name in interval for fact in graph_facts.get(name, ()))
            frames = [item.projection for item in rows]
            projection = fit_projection(_window(frames, facts), {})
            if any(item.is_window for item in rows):
                # The untrimmed wake spans establish the turn budget. Only the
                # window's own spans are internal to the replay.
                budget = projection_budget(projection)
                frames = [
                    window_judge_projection(item.projection) if item.is_window else item.projection
                    for item in rows
                ]
                projection = fit_projection(_window(frames, facts), {}, max_input_bytes=budget)
        else:
            at = measured[row.at]
            projection = at.projection
            if at.is_window:
                budget = projection_budget(projection)
                projection = window_judge_projection(projection)
        if named := measured[row.at].note_facts.get(index):
            existing = {item.citation for item in projection.facts}
            projection = replace(projection, facts=projection.facts + tuple(
                item for item in named if item.citation not in existing))
        answer = (
            await judge.judge(criterion, projection)
            if budget is None
            else await judge.judge(criterion, projection, max_input_bytes=budget)
        )
        if (evidence := current()) is not None:
            evidence.record(
                "trial_judge_result", index=index, stimulus_id=row.at, rubric=row.judge,
                verdict=answer.verdict, reasoning=answer.reasoning, citations=answer.citations,
                served_model=answer.served_model, error=answer.error,
            )
        judged.append(answer)
        if unavailable_cause(answer) is not None:
            break  # the locked judge is out: no later row is sent
    return tuple(results), tuple(judged)
