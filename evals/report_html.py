"""Render one private HTML report from frozen E6 runs, given oldest to newest."""

from __future__ import annotations

import argparse
import html
import json
import os
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any
from urllib.parse import urlsplit

from evals.judge import parse_judge_answer
from evals.outcome import FAIL, PASS, UNKNOWN
from nora.subject.effects import tool_outcome
from nora.subject.request_evidence import subject_instructions
from scripts.eval_report_html import CSS, badge, block, esc, key_values, when

Row = dict[str, Any]
CaseKey = tuple[str, str]
SPEND = ("requests", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
NOT_RECORDED = '<p class="not-recorded">not recorded</p>'
TASK_PREFIX = "task_execution "
CASE_PREFIX = "execute_case "
EXPECTATION = re.compile(r"<expectation(?:\s[^>]*)?>\n(.*?)\n</expectation>", re.DOTALL)


def _object(value: Any) -> Row:
    return value if isinstance(value, dict) else {}


def _decode(value: Any) -> Row:
    try:
        return _object(json.loads(value))
    except (ValueError, TypeError):
        return {}


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None


def _span(row: Row, field: str = "span_id") -> tuple[str, str] | None:
    trace_id, span_id = row.get("trace_id"), row.get(field)
    return (trace_id, span_id) if trace_id and span_id else None


def _trial_events(events: list[Row]) -> dict[str, list[list[Row]]]:
    # The SDK's case span parents the task and its evaluator. The case UUID
    # joins evidence recorded away from that span tree.
    spans = {_span(row): row for row in events
             if row.get("kind") in {"span_started", "span_finished"} and _span(row)}
    owners: dict[tuple[str, str] | None, tuple[str, str] | None] = {}

    def owner(key: tuple[str, str] | None) -> tuple[str, str] | None:
        path = set()
        while key in spans and key not in owners and key not in path:
            path.add(key)
            span = spans[key]
            name = span.get("name", "")
            parent = _span(span, "parent_span_id")
            if name.startswith(TASK_PREFIX):
                if not spans.get(parent, {}).get("name", "").startswith(CASE_PREFIX):
                    owners[key] = key
                    break
            elif name.startswith(CASE_PREFIX):
                owners[key] = key
                break
            key = parent
        result = owners.get(key)
        owners.update(dict.fromkeys(path, result))
        return result

    cases = {row["case_id"]: trial for row in events
             if row.get("kind") == "case_started" and row.get("case_id")
             and (trial := owner(_span(row)))}
    grouped: dict[tuple[str, str], list[Row]] = defaultdict(list)
    named: dict[str, list[list[Row]]] = defaultdict(list)
    known: set[tuple[str, str]] = set()
    for row in events:
        trial = cases.get(row.get("case_id")) or owner(_span(row))
        if trial is None:
            continue
        grouped[trial].append(row)
        name = row.get("name", "")
        if name.startswith(TASK_PREFIX) and trial not in known:
            named[name.removeprefix(TASK_PREFIX)].append(grouped[trial])
            known.add(trial)
    return named


@dataclass
class Case:
    statistics: Row = field(default_factory=dict)
    trials: list[Row] = field(default_factory=list)


@dataclass
class Run:
    id: str
    receipt: Row
    date_ms: int | None
    leak_scan: str | None
    cases: dict[CaseKey, Case]
    trials: dict[tuple[str, str], list[Row]]
    evidence_errors: list[str]


def _load_run(directory: Path) -> Run:
    receipt = _decode(_read_text(directory / "receipt.json"))
    cases = {(row["corpus"], row["id"]): Case(statistics=row)
             for row in receipt.get("cases") or []}
    for row in receipt.get("trials") or []:
        corpus, trial_id = row["corpus"], row["id"]
        cases.setdefault((corpus, trial_id.rsplit("/", 1)[0]), Case()).trials.append(row)

    captures: dict[str, list[list[Row]]] = defaultdict(list)
    started: Row = {}
    errors = [] if receipt else ["receipt.json missing or unreadable"]
    for path in sorted(directory.glob("run-*/events.jsonl")):
        source = _read_text(path)
        if source is None:
            errors.append(f"{path.parent.name}: events.jsonl unreadable")
            continue
        events = []
        for number, line in enumerate(source.removesuffix("\n").split("\n"), 1):
            event = _decode(line)
            if not event:
                errors.append(f"{path.parent.name}: unreadable event on line {number}")
                break
            events.append(event)
        first = next((row for row in events if row.get("kind") == "run_started"), {})
        if first and (not started or first.get("time_ns", 0) < started.get("time_ns", 0)):
            started = first
        for trial, groups in _trial_events(events).items():
            captures[trial].extend(groups)
        errors.extend(str(row.get("message") or row.get("error_type") or "not recorded")
                      for row in events if row.get("kind") == "run_failed")
    # Worker directories arrive in arbitrary order. Old serial receipts have no UUID.
    by_id = {(name, row["case_id"]): group for name, groups in captures.items()
             for group in groups for row in group
             if row.get("kind") == "case_started" and row.get("case_id")}
    trials: dict[tuple[str, str], list[Row]] = {}
    receipt_corpora: dict[str, list[str]] = defaultdict(list)
    for row in receipt.get("trials") or []:
        if case_id := row.get("case_id"):
            trials[row["corpus"], row["id"]] = by_id.get((row["id"], case_id), [])
        else:
            receipt_corpora[row["id"]].append(row["corpus"])
    for trial, corpora in receipt_corpora.items():
        groups = captures[trial]
        if len(corpora) == len(groups):
            for corpus, rows in zip(corpora, groups, strict=True):
                trials[corpus, trial] = rows
    stamp = started.get("time_ns")
    return Run(started.get("run_id") or directory.name, receipt,
               stamp // 1_000_000 if type(stamp) is int else None,
               _read_text(directory / "leak.txt"), cases, trials, errors)


def _run_header(run: Run) -> str:
    usage = _object(run.receipt.get("usage"))
    skipped = list(dict.fromkeys(
        kind
        for row in run.receipt.get("trials") or ()
        for kind in (row.get("not_replayed") or ())
        if isinstance(kind, str) and kind
    ))
    return (
        f"<h3>{esc(run.id)}</h3>"
        + key_values([
            ("date", when(run.date_ms) if run.date_ms is not None else None),
            ("subject SHA", run.receipt.get("subject_sha")),
            ("template reuse commit", _object(run.receipt.get("template_reuse")).get("commit")),
            *((("not replayed", ", ".join(skipped)),) if skipped else ()),
            *((key.replace("_", " "), usage.get(key)) for key in SPEND),
        ])
        + block("leak scan", run.leak_scan)
        + block("run stopped", run.receipt.get("stopped"))
        + block("run errors", run.evidence_errors or None)
    )


def _case_judge(statistics: Row) -> str:
    """The case's judge model and, when its judge was unavailable, where it stopped."""
    stopped = _object(statistics.get("stopped"))
    return key_values([
        ("judge served model", ", ".join(statistics.get("judge_served_models") or []) or None),
        ("stopped because", stopped.get("reason") if stopped else "not stopped"),
        *((("stopped at trial", stopped.get("trial")),
           ("served model at the stop", stopped.get("served_model"))) if stopped else ()),
    ])


def _table(headers: Sequence[str], rows: Iterable[Sequence[str]]) -> str:
    heading = "".join(f"<th>{esc(title)}</th>" for title in headers)
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>"
                   for row in rows)
    return f"<table><thead><tr>{heading}</tr></thead><tbody>{body}</tbody></table>"


def _category(trial: Row) -> str:
    if str(trial.get("validity_reason")).startswith("judge_unavailable:"):
        return "unclear"  # never judged: its case stopped, started or not
    if trial.get("execution") not in (None, PASS):
        return "setup error"
    if trial.get("execution") == PASS and trial.get("validity") == PASS:
        if trial.get("behavior") == PASS:
            return "passed"
        if trial.get("behavior") == FAIL:
            return "failed"
    return "unclear"


def _summary(runs: Sequence[Run]) -> str:
    selected: dict[CaseKey, tuple[int, int, Run, Case]] = {}
    counts: dict[str, Counter[str]] = {}
    for number, run in enumerate(runs):
        for corpus in run.receipt.get("corpora") or []:
            counts.setdefault(corpus["corpus"], Counter())
        for index, (key, case) in enumerate(run.cases.items()):
            selected[key] = number, index, run, case
    cases = []
    for (corpus, identifier), (number, index, run, case) in sorted(selected.items()):
        counts.setdefault(corpus, Counter()).update(_category(trial) for trial in case.trials)
        cases.append((
            esc(corpus), esc(identifier), f'<a href="#run-{number}-case-{index}">{esc(run.id)}</a>',
            *(esc(UNKNOWN if (value := case.statistics.get(name)) is None else value)
              for name in ("pass_at_k", "pass_hat_k")),
        ))

    columns = ("passed", "failed", "unclear", "setup error")
    totals = []
    for corpus, tally in sorted(counts.items()):
        graded = tally["passed"] + tally["failed"]
        rate = f"{tally['passed'] / graded:.1%}" if graded else None
        totals.append((esc(corpus), *(esc(tally[key]) for key in columns), esc(rate)))
    return (
        "<h2>Summary by corpus</h2>"
        + (_table(("corpus", *columns, "pass rate"), totals) if totals else NOT_RECORDED)
        + "<h2>Case results</h2>"
        + (_table(("corpus", "case", "run", "pass@k", "pass^k"), cases)
           if cases else NOT_RECORDED)
    )


def _argument_value(value: Any) -> str:
    rendered = json.dumps(value, ensure_ascii=False, default=str)
    if len(rendered) > 300:
        return (f"<details><summary>{esc(len(rendered))} characters</summary>"
                f"<pre>{esc(rendered)}</pre></details>")
    return esc(rendered)


def _arguments(arguments: Any) -> str:
    if not isinstance(arguments, dict):
        return block("input", arguments)
    rows = "".join(
        f"<tr><th>{esc(name)}</th><td>{_argument_value(value)}</td></tr>"
        for name, value in arguments.items())
    return f"<table>{rows}</table>" if rows else '<p class="not-recorded">no arguments</p>'


def _tools(events: list[Row]) -> str:
    def key(row: Row) -> tuple[Any, ...]:
        return (row.get("invocation_id"), row.get("attempt_id"),
                _object(row.get("tool")).get("toolUseId"))

    calls: list[tuple[Row, Row]] = []
    pending: dict[tuple[Any, ...], int] = {}
    for row in events:
        if row.get("kind") == "tool_started":
            pending[key(row)] = len(calls)
            calls.append((row, {}))
        elif row.get("kind") == "tool_finished":
            index = pending.pop(key(row), None)
            if index is None:
                calls.append((row, row))
            else:
                calls[index] = (calls[index][0], row)

    entries = []
    for index, (start, finish) in enumerate(calls, 1):
        tool = _object(start.get("tool")) or _object(finish.get("tool"))
        result = _object(finish.get("result"))
        outcome = tool_outcome(result)
        status = outcome.get("status") or result.get("status")
        entries.append(
            f"<p>{index}. {esc(tool.get('name'))} — {badge(status, prefix='tool')}</p>"
            + "<h5>Arguments</h5>" + _arguments(tool.get("input"))
            + key_values([("result status", result.get("status")),
                          ("reason", outcome.get("reason") or finish.get("error_type")),
                          ("note", outcome.get("note") or result.get("note"))])
            + block("result body", result.get("content"))
        )
    return "<h4>Tool calls</h4>" + ("".join(entries) or NOT_RECORDED)


def _judge_answer(response: Row) -> tuple[str | None, str | None, str | None]:
    if not response:
        return None, None, None
    try:
        reasoning, verdict, _ = parse_judge_answer(response["choices"][0]["message"]["content"])
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        return None, None, "unreadable judge response"
    return verdict, reasoning, None


def _request_messages(request: Row) -> str:
    messages = request.get("messages")
    if not isinstance(messages, list) or not messages:
        return '<p class="not-recorded">not recorded</p>'
    parts = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        body = content if isinstance(content, str) else json.dumps(
            content, indent=2, ensure_ascii=False, default=str)
        parts.append(f"<h6>{esc(message.get('role'))}</h6><pre>{esc(body)}</pre>")
    return "".join(parts) or '<p class="not-recorded">not recorded</p>'


def _rubric(request: Row) -> str | None:
    for message in request.get("messages") or []:
        content = message.get("content") if message.get("role") == "user" else None
        if isinstance(content, str) and (match := EXPECTATION.match(content)):
            return html.unescape(match[1])
    return None


def _models(events: list[Row]) -> str:
    judge_spans = {_span(row) for row in events if _span(row)
                   and _object(row.get("attributes")).get("nora.model.role") == "judge"}
    requests: dict[str, Row] = {}
    finishes: dict[str, Row] = {}
    judges: dict[str, Row] = {}
    for row in events:
        attributes = _object(row.get("attributes"))
        attempt = row.get("transport_attempt_id") or attributes.get("transport_attempt_id")
        if not attempt:
            continue
        if row.get("name") == "nora.model.request":
            requests[attempt] = _decode(attributes.get("nora.model.request.body"))
            if _span(row) in judge_spans:
                judges.setdefault(attempt, {})
        if row.get("kind") == "transport_response" and row.get("model_role") == "judge":
            judges[attempt] = row
        if row.get("kind") == "transport_finished":
            finishes[attempt] = row

    subjects = [request for attempt, request in requests.items() if attempt not in judges]
    instructions = subject_instructions({"model_calls": subjects})
    entries = []
    for index, (attempt, response) in enumerate(judges.items(), 1):
        verdict, reasoning, error = _judge_answer(_object(response.get("response")))
        request = requests.get(attempt, {})
        entries.append(
            f"<details><summary>Judge {index} — {badge(verdict)}</summary>"
            + key_values([("requested model", request.get("model")),
                          ("served model", response.get("served_model")),
                          ("error", finishes.get(attempt, {}).get("error_type") or error)])
            + f"<h5>Rubric</h5><pre>{esc(_rubric(request))}</pre>"
            + f"<h5>Reasoning</h5><pre>{esc(reasoning)}</pre>"
            + ("<details><summary>Request messages</summary>"
               f"{_request_messages(request)}</details>")
            + "</details>"
        )
    return (block("transmitted subject instructions", instructions.get("messages") or None)
            + "<h4>Judges</h4>" + ("".join(entries) or NOT_RECORDED))


def _host(row: Row) -> str | None:
    raw = row.get("path") or row.get("host")
    if not isinstance(raw, str):
        return None
    try:
        return urlsplit(raw if "://" in raw or raw.startswith("//") else "//" + raw).hostname
    except ValueError:
        return None


def _stimuli(events: list[Row]) -> str:
    stimuli = []
    replies = []
    for row in events:
        kind = row.get("kind")
        if kind == "stimulus.started":
            stimuli.append(
                f"<h5>{esc(row.get('stimulus_id'))}</h5>"
                + key_values([("recorded at", when(row.get("at_ms")))])
                + block("declared input", row.get("input"))
            )
        elif kind == "stimulus.advanced":
            stimuli.append(key_values([
                ("advanced stimulus", row.get("stimulus_id")), ("rule", row.get("rule")),
                ("seconds", row.get("seconds")), ("recorded at", when(row.get("at_ms"))),
            ]))
        elif kind == "window.marked":
            stimuli.append(key_values([
                ("window marked", row.get("stimulus_id")),
                ("not replayed", ", ".join(row.get("not_replayed") or []) or None),
            ]))
        elif kind == "stimulus.settled" and row.get("state") in {
                "delivered", "silent", "declined_at_admission"}:
            replies.append(
                f"<p>{esc(row.get('stimulus_id'))} — {esc(row.get('state'))}</p>"
                + (f"<pre>{esc(row.get('text'))}</pre>" if row["state"] == "delivered"
                   else f"<p>{esc(row.get('reason'))}</p>")
            )
    return ("<h4>Stimulus</h4>" + ("".join(stimuli) or NOT_RECORDED)
            + "<h4>Nora's delivered reply</h4>" + ("".join(replies) or NOT_RECORDED))


def _diagnostics(events: list[Row]) -> str:
    world = [(esc(row.get("service")), esc(_host(row)))
             for row in events if row.get("kind") == "world.unavailable"]
    errors = []
    for row in events:
        kind = row.get("kind")
        if kind == "case_result":
            if error := _object(row.get("result")).get("error"):
                errors.append((kind, error))
        elif kind == "projection.budget_exceeded" or (
                kind == "trial.cut" and row.get("status") != PASS):
            errors.append((kind, row.get("reason") or row.get("error") or row.get("phase")))
        elif row.get("error_type"):
            errors.append((kind, row["error_type"]))
    return (
        "<h4>World unavailable</h4>"
        + (_table(("service", "host"), world) if world else NOT_RECORDED)
        + "<h4>Errors</h4>"
        + (key_values(errors) if errors else NOT_RECORDED)
    )


_COVERAGE = ("embedded", "owed", "given_up", "input_unreachable", "input_unusable")


def _short_of_input(trial: Row) -> str:
    short = [kind for kind, counts in sorted(_object(trial.get("index_coverage")).items())
             if _object(counts).get("input_unreachable")]
    return f" · index short of input: {esc(', '.join(short))}" if short else ""


def _not_replayed_note(trial: Row) -> str:
    kinds = [k for k in (trial.get("not_replayed") or ()) if isinstance(k, str) and k]
    return f" · not replayed: {esc(', '.join(kinds))}" if kinds else ""


def _index_coverage(trial: Row) -> str:
    """The trial's graph-search index per kind; a short-of-input kind is named."""
    kinds = _object(trial.get("index_coverage"))
    rows = [(esc(kind), *(esc(_object(counts).get(key)) for key in _COVERAGE),
             "short of input" if _object(counts).get("input_unreachable") else "")
            for kind, counts in sorted(kinds.items())]
    return "<h4>Index coverage</h4>" + (
        _table(("kind", *(key.replace("_", " ") for key in _COVERAGE), ""), rows)
        if rows else NOT_RECORDED)


def _try(trial: Row, events: list[Row]) -> str:
    usage = _object(trial.get("usage"))
    result = next((_object(row.get("result")) for row in events
                   if row.get("kind") == "case_result"), {})
    explanation = next((_object(row.get("attributes")).get("gen_ai.evaluation.explanation")
                        for row in events if row.get("kind") == "span_finished"
                        and row.get("name") == "evaluator TrialVerdict"), None)
    elapsed_ms = None
    for row in events:
        if row.get("kind") == "span_finished" and row.get("name") == (
                TASK_PREFIX + trial["id"]):
            start, end = row.get("start_time"), row.get("end_time")
            if type(start) is int and type(end) is int and end >= start:
                elapsed_ms = (end - start) / 1_000_000
    behavior = trial.get("behavior") or result.get("verdict")
    return (
        f'<details class="wake"><summary>{esc(trial["id"])} — {badge(behavior)}'
        f' · execution {badge(trial.get("execution"))}'
        f' · validity {badge(trial.get("validity"))}{_short_of_input(trial)}'
        f'{_not_replayed_note(trial)}</summary>'
        + key_values([
            ("roll-up explanation", explanation),
            ("validity reason", trial.get("validity_reason")),
            *((("not replayed", ", ".join(trial.get("not_replayed") or [])),)
              if trial.get("not_replayed") else ()),
            ("subject served models", ", ".join(trial.get("subject_served_models") or []) or None),
            *((key.replace("_", " "), usage.get(key)) for key in SPEND),
            ("external calls", usage.get("external_calls")),
            ("DB read time (ms)", usage.get("db_read_ms")),
            ("model latency (ms)", usage.get("latency_ms")),
            ("trial elapsed (ms)", elapsed_ms),
        ])
        + _index_coverage(trial)
        + _stimuli(events) + _tools(events) + _models(events) + _diagnostics(events)
        + "</details>"
    )


def _history(runs: Sequence[Run]) -> str:
    sections = ["<h2>Run details</h2>"]
    for number, run in enumerate(runs):
        sections.append(f"<h3>{esc(run.id)}</h3>")
        for index, ((corpus, identifier), case) in enumerate(run.cases.items()):
            tries = "".join(_try(row, run.trials.get((corpus, row["id"]), []))
                            for row in case.trials)
            sections.append(
                f'<details class="case" id="run-{number}-case-{index}">'
                f"<summary>{esc(corpus)} / {esc(identifier)}</summary>"
                + _case_judge(case.statistics) + (tries or NOT_RECORDED) + "</details>"
            )
        if not run.cases:
            sections.append(NOT_RECORDED)
    return "".join(sections)


def render(output: Path, directories: Sequence[Path]) -> None:
    """Re-render frozen evidence with no runtime setup or external reads."""
    runs = [_load_run(directory) for directory in directories]
    page = (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        f"<title>E6 run report</title><style>{CSS}</style></head><body>"
        "<h1>E6 run report</h1><h2>Runs included</h2>"
        + "".join(_run_header(run) for run in runs)
        + _summary(runs) + _history(runs) + "</body></html>"
    )
    # Keep private evidence owner-only even when replacing an existing report.
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=output.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(page)
            file.close()
            os.replace(temporary, output)
        finally:
            temporary.unlink(missing_ok=True)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, metavar="OUT.html")
    parser.add_argument("runs", type=Path, nargs="+", metavar="RUN_DIR")
    args = parser.parse_args(argv)
    render(args.output, args.runs)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
