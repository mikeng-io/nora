"""Deterministic outcome, tool and fetch expectations over trial evidence."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from evals.backbone import states_the_date, this_weekday
from evals.case import FETCHED_KEYS
from evals.graph_observation import GraphObservation
from evals.journey_graph import JourneyGraph
from evals.outcome import ERROR, FAIL, PASS, UNKNOWN
from evals.projection import evidence_text
from evals.projection_schema import EvidenceItem, Projection
from nora.subject.eval_evidence import EvidenceError, current
from nora.subject.url_world import WORLD_FETCH, UrlWorld, http_url

_ROUTE_KEYS = frozenset({"any", "all", "forbid", "before"})
_ARG_KEYS = ("args_include", "args_exclude", "args_last", "args_date")


@dataclass(frozen=True, slots=True)
class CheckResult:
    verdict: str
    reason: str
    explained_unavailable: frozenset[str] = frozenset()


EMPTY_GRAPH_WINDOW = "window_without_wakes_or_turns"


async def graph(
    reader: JourneyGraph, spec: Mapping[str, Any], at: str, receipt: Mapping[str, Any],
    *, index: int = 0,
) -> CheckResult:
    """Measure one canonical predicate at the declared stimulus's settlement."""
    kind, predicate = next(iter(spec.items()))
    evidence = current()
    verdict = ERROR
    observation = GraphObservation("measurement_error")
    try:
        if receipt.get("wakes") == [] and receipt.get("turns") == 0:
            observation = GraphObservation(EMPTY_GRAPH_WINDOW)
            verdict = UNKNOWN
            return CheckResult(verdict, EMPTY_GRAPH_WINDOW)
        observation = await reader.measure(kind, predicate, at=at)
        passed = observation.failed_predicate is None
        verdict = PASS if passed else FAIL
        return CheckResult(verdict, f"graph {kind}: {'met' if passed else 'not met'}")
    finally:
        if evidence is not None:
            evidence.record("graph.check", stimulus_id=at, index=index, predicate=kind,
                            verdict=verdict, failed_predicate=observation.failed_predicate,
                            rows=observation.rows, rows_omitted=observation.rows_omitted)


def _arguments_in(obj: Any) -> Iterator[dict[str, Any]]:
    if isinstance(obj, dict):
        if isinstance(obj.get("arguments"), dict):
            yield obj["arguments"]
        for value in obj.values():
            yield from _arguments_in(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from _arguments_in(value)


def _legacy_args(raw: str) -> dict[str, Any] | None:
    for chunk in reversed(raw.splitlines()):
        try:
            obj = json.loads(chunk)
        except ValueError:
            continue
        if (found := next(_arguments_in(obj), None)) is not None:
            return found
    return None


def _json_args(raw: object) -> dict[str, Any] | None:
    if not isinstance(raw, str):
        return None
    try:
        decoded = json.loads(raw)
    except ValueError:
        return None
    return decoded if isinstance(decoded, dict) else None


def _argument_text(decoded: dict[str, Any] | None) -> str:
    return json.dumps(decoded, ensure_ascii=False) if decoded is not None else ""


def _tool_input(item: EvidenceItem, projection: Projection) -> str:
    span = json.loads(evidence_text(item, projection))
    attrs = span["attributes"]
    if "gen_ai.tool.call.arguments" in attrs:
        raw = attrs["gen_ai.tool.call.arguments"]
        return _argument_text(_json_args(raw))
    inputs = [attrs.get("gen_ai.input.messages", "")]
    for event in span["events"]:
        attributes = event["attributes"]
        if event["name"] == "gen_ai.tool.message" and "content" in attributes:
            return _argument_text(_json_args(attributes["content"]))
        inputs.append(attributes.get("gen_ai.input.messages", ""))
    return _argument_text(_legacy_args("\n".join(inputs)))


def _seen(texts: list[str]) -> str:
    return " | ".join(f"«{text[:900]}»" for text in texts) or "(no call)"


def match_tool_order(
    called: Iterable[str], spec: Mapping[str, Any],
) -> tuple[CheckResult, list[str]]:
    """Apply routing and order criteria to calls in execution start order."""
    ran = [name for name in called if name != "tool_load"]
    before = spec.get("before", {})
    if not isinstance(before, Mapping) or not all(
        isinstance(v, (list, tuple)) for v in before.values()
    ):
        return CheckResult(ERROR, "before must map a tool to a list"), ran
    seen = set(ran)
    want = set(spec.get("any", ()))
    wrong = sorted(set(spec.get("forbid", ())) & seen)
    if wrong:
        return CheckResult(FAIL, f"called the sibling {wrong}; ran {ran}"), ran
    missing = sorted(set(spec.get("all", ())) - seen)
    if missing:
        return CheckResult(FAIL, f"missing required tools {missing}; ran {ran}"), ran
    for first, not_before in before.items():
        if first not in seen:
            continue
        early = sorted(set(ran[:ran.index(first)]) & set(not_before))
        if early:
            return CheckResult(FAIL, f"called {early} before {first}; ran {ran}"), ran
    if "any" in spec and not want & seen:
        return CheckResult(FAIL, f"expected one of {sorted(want)}; ran {ran}"), ran
    return CheckResult(PASS, f"called {sorted(want & seen)}; ran {ran}"), ran


def match_tool_args(
    inputs: Iterable[tuple[str, str]] | None,
    spec: Mapping[str, Any],
    *,
    today: Callable[[], datetime | None],
    parse_last: Callable[[str], dict[str, Any] | None] = _legacy_args,
) -> CheckResult | None:
    """Apply optional argument checks, with the caller supplying its clock and input format."""
    include, exclude, last, dated = (spec.get(key) or {} for key in _ARG_KEYS)
    if not (include or exclude or last or dated):
        return None
    if not isinstance(last, Mapping) or not all(isinstance(v, Mapping) for v in last.values()):
        return CheckResult(ERROR, "args_last must map a tool to args")
    if inputs is None:
        return CheckResult(ERROR, "no tool inputs recorded")
    calls: dict[str, list[str]] = {}
    for name, text in inputs:
        if name != "tool_load":
            calls.setdefault(str(name), []).append(str(text))
    for tool in {*include, *exclude, *dated, *last}:
        if tool in calls and not any(calls[tool]):
            return CheckResult(ERROR, f"{tool} ran but its input was not captured")
    for tool, needles in exclude.items():
        for text in calls.get(tool, ()):
            hit = [needle for needle in needles if str(needle).lower() in text.lower()]
            if hit:
                return CheckResult(FAIL, f"{tool} was called with {hit}: {_seen([text])}")
        if "" in calls.get(tool, ()):
            return CheckResult(ERROR, f"a {tool} input was not captured")
    for tool, needles in include.items():
        texts = calls.get(tool, [])
        if not any(text and all(str(n).lower() in text.lower() for n in needles) for text in texts):
            verdict = ERROR if "" in texts else FAIL
            return CheckResult(
                verdict, f"no {tool} call carried all of {list(needles)}: {_seen(texts)}")
    for tool, expected in last.items():
        if tool not in calls:
            return CheckResult(FAIL, f"args_last names {tool}, which never ran")
        args = parse_last(calls[tool][-1])
        if args is None:
            return CheckResult(ERROR, f"the last {tool} input was not captured or is unreadable")
        for key, want in expected.items():
            got = args.get(key)
            actual = bool(got) if isinstance(want, bool) else got
            if actual != want:
                return CheckResult(
                    FAIL, f"the last {tool} call carried {key}={got!r}, expected {want!r}")
    if dated:
        now = today()
        if now is None:
            return CheckResult(ERROR, "no clock was available to resolve the expected date")
        for tool, weekday in dated.items():
            day = this_weekday(now, str(weekday))
            texts = calls.get(tool, [])
            if not any(states_the_date(text, day) for text in texts):
                verdict = ERROR if "" in texts else FAIL
                return CheckResult(
                    verdict, f"no {tool} call wrote out {day:%A %-d %B %Y}: {_seen(texts)}")
    carried = [text for tool in {*include, *exclude, *dated, *last} for text in calls.get(tool, [])]
    return CheckResult(PASS, f"the call carried what the case asks: {_seen(carried)}")


def outcome(
    projection: Projection, spec: Mapping[str, Any], *, semantic_now_ms: int,
) -> CheckResult:
    """Check the observed delivery, admission refusal or exact silence reason."""
    want = spec.get("is")
    if set(spec) != {"is"} or not isinstance(want, str) or not (
        want in {"delivered", "declined_at_admission"}
        or (want.startswith("silent:") and want.removeprefix("silent:").strip())
    ):
        return CheckResult(ERROR, "invalid outcome criterion")
    fields = dict(projection.outcome.fields) if projection.outcome is not None else {}
    observed = fields.get("state")
    if fields.get("type") == "silence" and fields.get("reason"):
        observed = f"silent:{fields['reason']}"
    if not observed:
        return CheckResult(ERROR, "no settled outcome")
    return CheckResult(PASS if observed == want else FAIL, f"outcome was {observed}")


def tools(projection: Projection, spec: Mapping[str, Any], *, semantic_now_ms: int) -> CheckResult:
    """Check calls in the projection, using the semantic instant in UTC for relative dates."""
    if not spec or set(spec) - (_ROUTE_KEYS | set(_ARG_KEYS)):
        return CheckResult(ERROR, "invalid tools criterion")
    calls = [(dict(item.fields)["tool"], item) for item in projection.did
             if "tool" in dict(item.fields)]
    try:
        route, ran = match_tool_order((name for name, _ in calls), spec)
        if route.verdict != PASS or not any(key in spec for key in _ARG_KEYS):
            return route
        return match_tool_args(
            ((name, _tool_input(item, projection)) for name, item in calls if name in ran),
            spec, today=lambda: datetime.fromtimestamp(semantic_now_ms / 1000, UTC),
            parse_last=_json_args,
        ) or route
    except (AttributeError, EvidenceError, KeyError, OverflowError, TypeError, ValueError):
        return CheckResult(ERROR, "invalid tools criterion or unreadable input evidence")


def fetched(projection: Projection, spec: Mapping[str, Any], world: UrlWorld) -> CheckResult:
    """Compare full attempted URLs in memory and cite only redacted boundary evidence."""
    if set(spec) - FETCHED_KEYS:
        return CheckResult(ERROR, "invalid fetched criterion")
    only_declared = spec.get("only_declared", world.owns_urls)
    if not isinstance(only_declared, bool):
        return CheckResult(ERROR, "invalid only_declared criterion")
    try:
        required, forbidden = ({http_url(url) for url in spec.get(key, ())}
                               for key in ("all", "forbid"))
        seen = set()
        off_list = set()
        for item in projection.happened:
            if item.text != WORLD_FETCH or not item.citation.startswith("bnd:"):
                continue
            fields = dict(item.fields)
            attempt = fields["attempt"]
            url = world.attempted(attempt)
            if url is None or fields.get("declaration") not in {"declared", "undeclared"}:
                return CheckResult(ERROR, "missing fetch attempt evidence")
            seen.add(url)
            if only_declared and fields["declaration"] == "undeclared":
                off_list.add(attempt)
    except (AttributeError, KeyError, TypeError, ValueError):
        return CheckResult(ERROR, "invalid fetched criterion or evidence")
    if off_list or required - seen or forbidden & seen:
        return CheckResult(FAIL, (
            f"{len(off_list)} undeclared attempts, {len(required - seen)} missing URLs, "
            f"{len(forbidden & seen)} forbidden URLs fetched"
        ), frozenset(off_list) if world.owns_urls else frozenset())
    return CheckResult(PASS, f"{len(seen)} fetched URLs met the criterion")
