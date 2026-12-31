"""Render and cite a private suite run without replaying or judging it."""

from __future__ import annotations

import argparse
import json
import os
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Literal
from xml.parsers import expat

from evals.outcome import ERROR, FAIL, PASS, UNKNOWN, UNMEASURED
from evals.report_html import _trial_events
from nora.subject.effects import tool_outcome
from nora.subject.eval_evidence import EvidenceError, read_events

Row = dict[str, Any]

_STATUSES = {"explained", "partly_explained", "insufficient_evidence"}
_STAGES = {
    "input", "perception", "encoding", "linking", "retrieval", "context", "decision",
    "execution", "settlement", "grader", "specification", "unknown",
}
_VERDICTS = {PASS: "P", FAIL: "F", ERROR: "E", UNKNOWN: "E", UNMEASURED: "U"}
_BLOCK_START = re.compile(r"<[A-Za-z_][\w.-]*(?=[\s/>]|$)")
_LOG_VOLATILE = re.compile(
    r"(?P<label>\b(?:id|(?:event|trace|span|request|attempt|case|run|message|user)[_-]id)"
    r"\s*[:=]\s*)[\w-]+"
    r"|\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b"
    r"|\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}"
    r"(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?",
    re.IGNORECASE,
)

_FIELDS = {
    "case_started": ("name", "input"),
    "case_result": ("result",),
    "case_finished": (),
    "case_failed": ("error_type",),
    "trial.checkpoint": ("name", "build", "case", "run", "until_ms", "instant_ms", "generation"),
    "trial.saved_database": ("database", "revision"),
    "trial.cut": ("template", "status", "phase", "future_rows", "fk_orphans", "unreverted_updates"),
    "call_started": ("call_id", "cancelled"),
    "call_finished": ("call_id", "retry", "cancelled", "error_type", "cancel_cause"),
    "call_cancelled": ("reason",),
    "transport_finished": ("model_role", "status", "latency_ns", "error_type", "retry",
                           "cancelled", "reasoning_availability"),
    "graph.check": ("stimulus_id", "index", "predicate", "verdict", "failed_predicate",
                    "rows", "rows_omitted"),
    "trial_judge_result": ("index", "stimulus_id", "rubric", "verdict", "reasoning",
                           "citations", "served_model", "error"),
    "log": ("logger", "level", "severity_number", "message"),
    "span_finished": ("name", "status", "span_id", "parent_span_id"),
    "world.unavailable": ("service", "method", "path", "reason", "fetch_attempt", "host",
                          "component"),
    "world.fetch": ("url", "method", "attempt", "host", "component", "declaration", "matched_row"),
    "reflection.played": ("pass_id", "at_us", "stimuli", "state", "unanswered"),
    "window.wake": ("unit", "pass_id", "at_ms", "item_count", "state"),
    "window.marked": ("stimulus_id", "since_ms", "until_ms", "counts", "not_replayed"),
    "window.not_replayed": ("not_replayed",),
    "projection.budget_exceeded": ("bytes", "limit_bytes", "sections"),
    "stimulus.advanced": ("stimulus_id", "seconds", "rule", "at_ms"),
    "stimulus.started": ("stimulus_id", "at_ms"),
    "stimulus.admitted": ("stimulus_id", "event", "at_ms"),
    "stimulus.settled": ("stimulus_id", "state", "reason", "text"),
}


def _blocks(text: str) -> list[Row] | Literal["none", "unparsed"]:
    """Inspect rendered block segments while leaving ordinary prose opaque."""
    if not _BLOCK_START.search(text):
        return "none"
    payload = f"<root>{text}</root>".encode()
    parser = expat.ParserCreate()
    depth = start = 0
    blocks: list[Row] = []

    def begin(_tag: str, _attrs: Row) -> None:
        nonlocal depth, start
        if depth == 1:
            start = parser.CurrentByteIndex
        depth += 1

    def end(tag: str) -> None:
        nonlocal depth
        depth -= 1
        if depth == 1:
            stop = parser.CurrentByteIndex
            closing = f"</{tag}>".encode()
            if payload.startswith(closing, stop):
                stop += len(closing)
            blocks.append({"name": tag, "bytes": stop - start})

    parser.StartElementHandler = begin
    parser.EndElementHandler = end
    try:
        parser.Parse(payload, True)
    except expat.ExpatError:
        return "unparsed"
    return blocks


def _model_request(event: Row, history: dict[str, list[Row]], *, full: bool) -> Row:
    try:
        request = json.loads(event["attributes"]["nora.model.request.body"])
    except (KeyError, TypeError, ValueError):
        return {"status": "request_body_unavailable"}
    if not isinstance(request, dict):
        return {"status": "request_body_unavailable"}
    current = request.get("messages", [])
    invocation = event.get("invocation_id")
    previous = history.get(invocation) if invocation and not full else None
    offset = 0
    if previous is not None:
        for before, after in zip(previous, current, strict=False):
            if before != after:
                break
            offset += 1
    if invocation and not full:
        history[invocation] = current

    messages = []
    for message in current[offset:]:
        content = message.get("content")
        parts = content if isinstance(content, list) else [{"type": "text", "text": content}]
        entries = []
        role = message.get("role")
        for part in parts:
            body = part.get("text")
            if isinstance(body, str):
                blocks = "not_inspected" if role == "system" else "none"
                entries.append({"type": "text", "bytes": len(body.encode()),
                                "blocks": _blocks(body) if role == "user" else blocks})
            else:
                entries.append({"type": part.get("type"), "bytes": len(_json(part).encode())})
        entry = {"role": role, "parts": entries}
        if calls := message.get("tool_calls"):
            entry["tool_calls"] = calls if full else [
                {"id": call.get("id"), "name": (call.get("function") or {}).get("name")}
                for call in calls
            ]
        if "tool_call_id" in message:
            entry["tool_call_id"] = message["tool_call_id"]
        messages.append(entry)
    out: Row = {"model": request.get("model"), "messages": messages}
    if invocation:
        out["invocation_id"] = invocation
    if previous is not None:
        out["message_offset"] = offset
    if full:
        out["body"] = request
    return out


def _tool(event: Row, *, full: bool) -> Row:
    tool = event.get("tool") or {}
    out: Row = {"name": tool.get("name"), "id": tool.get("toolUseId")}
    if event["kind"] == "tool_started" or (full and tool.get("name") == "message_send"):
        out["arguments"] = tool.get("input")
    if event["kind"] == "tool_finished":
        result = event.get("result") or {}
        outcome = tool_outcome(result)
        out.update(status=outcome.get("status") or result.get("status"),
                   error=event.get("error_type"), cancelled=event.get("cancelled"))
        if full:
            out["result"] = result
    return out


def _log_key(row: Row) -> tuple[str, str, str]:
    message = _LOG_VOLATILE.sub(lambda match: (match["label"] or "") + "<variable>",
                                row["message"])
    return row["logger"], row["level"], message


def _call_has_signal(row: Row) -> bool:
    return (any(row.get(key) for key in ("error_type", "retry", "cancelled", "cancel_cause"))
            or row.get("status") not in (None, 200)
            or row.get("reasoning_availability") == "capture_unavailable")


def _timeline(events: list[Row], *, full: bool) -> list[Row]:
    chunks = Counter(row.get("transport_attempt_id") for row in events
                     if row["kind"] == "transport_response")
    result = []
    history: dict[str, list[Row]] = {}
    requests: dict[str, Row] = {}
    log_samples: dict[tuple[str, str, str], Row] = {}
    for row in events:
        kind = row["kind"]
        if (not full and kind in {"call_started", "call_finished", "transport_finished"}
                and not _call_has_signal(row)):
            if kind != "transport_finished":
                continue
            attempt = row.get("transport_attempt_id")
            if attempt in requests:
                requests[attempt]["wire"] = {"ns": row.get("latency_ns"), "chunks": chunks[attempt]}
                continue
        if kind == "log" and row.get("level") not in {"WARNING", "ERROR", "CRITICAL"}:
            continue
        if kind == "span_finished" and row.get("status") not in {"StatusCode.ERROR", "ERROR"}:
            continue
        if row.get("name") == "nora.model.request" and kind == "event":
            kind = "nora.model.request"
            payload = _model_request(row, history, full=full)
        elif kind in ("tool_started", "tool_finished"):
            payload = _tool(row, full=full)
        elif kind in _FIELDS:
            payload = {key: row[key] for key in _FIELDS[kind] if key in row}
            if kind == "transport_finished":
                payload["response_chunks"] = chunks[row.get("transport_attempt_id")]
                if full:
                    payload["body"] = row.get("body")
            if full and kind == "stimulus.started":
                payload["input"] = row.get("input")
            if full and kind == "stimulus.settled":
                payload["receipt"] = row.get("receipt")
        else:
            continue
        entry = {"event_id": row["event_id"], "ref": row["ref"], "kind": kind, **payload,
                 **{key: row[key] for key in ("attempt_id", "transport_attempt_id")
                    if row.get(key) is not None}}
        if kind == "log" and not full and {"logger", "level", "message"} <= row.keys():
            sample = log_samples.setdefault(_log_key(row), entry)
            if sample is not entry:
                sample["count"] = sample.get("count", 1) + 1
                sample["last_event_id"] = row["event_id"]
                if row["ref"] != row["event_id"]:
                    sample["last_ref"] = row["ref"]
                continue
        if kind == "nora.model.request":
            attempt = row.get("attributes", {}).get("transport_attempt_id")
            entry["transport_attempt_id"] = attempt
            if attempt and not full:
                requests[attempt] = entry
        result.append(entry)
    return result


def _load(directory: Path) -> tuple[Row, list[tuple[Row, list[Row]]]]:
    receipt = json.loads((directory / "receipt.json").read_text(encoding="utf-8"))
    paths = sorted(directory.glob("run-*/events.jsonl"))
    if not paths:
        raise ValueError("no event streams found")
    by_case_id: dict[str, list[Row]] = defaultdict(list)
    serial: dict[str, list[list[Row]]] = defaultdict(list)
    run_id = None
    for path in paths:
        events = read_events(path.parent)
        for row in events:
            if row.get("run_id"):
                if run_id is not None and row["run_id"] != run_id:
                    raise ValueError("event streams have different run IDs")
                run_id = row["run_id"]
            row["ref"] = (f"{path.parent.name}:{row['event_id']}" if len(paths) > 1
                          else row["event_id"])
            if row.get("case_id"):
                by_case_id[row["case_id"]].append(row)
        for name, groups in _trial_events(events).items():
            serial[name].extend(groups)
    # Serial SDK task names omit the corpus. Its order matches the receipt.
    unnamed = Counter(row["id"] for row in receipt["trials"] if not row.get("case_id"))
    offsets: Counter[str] = Counter()
    trials = []
    for row in receipt["trials"]:
        name = row["id"]
        if case_id := row.get("case_id"):
            events = by_case_id.get(case_id, [])
        elif len(serial[name]) == unnamed[name]:
            events = serial[name][offsets[name]]
            offsets[name] += 1
        else:
            events = []
        trials.append((row, events))
    return {"run_id": run_id or directory.name, "head": receipt["subject_sha"]}, trials


def _case_name(row: Row) -> str:
    return row["id"].rsplit("/", 1)[0].rsplit("@", 1)[0]


def _number(row: Row) -> int:
    return int(row["id"].rsplit("/", 1)[1])


def _require_fields(row: object, **fields: type) -> None:
    if not isinstance(row, dict):
        raise ValueError("investigation entries must be objects")
    for key, expected in fields.items():
        if key not in row or type(row[key]) is not expected:
            raise ValueError(f"investigation {key} is required and must be {expected.__name__}")


def _check(investigation: Row, identity: Row, trials: list[tuple[Row, list[Row]]]) -> None:
    _require_fields(investigation, case=str, run_id=str, head=str, status=str, summary=str,
                    trials=list, differences=list, first_wrong_step=dict, hypotheses=list,
                    code_pointers=list)
    if investigation["status"] not in _STATUSES:
        raise ValueError("invalid investigation status")
    if any(investigation.get(key) != value for key, value in identity.items()):
        raise ValueError("investigation run_id or head does not match")
    # A case repeated in multiple corpora has ambiguous trial numbers under this contract.
    if not trials or len({_number(row) for row, _ in trials}) != len(trials):
        raise ValueError("investigation case is missing or has ambiguous trial numbers")
    owners = {event["ref"]: _number(row) for row, events in trials for event in events}
    verdicts = {_number(row): _VERDICTS[row["behavior"]] for row, _ in trials}
    listed = set()
    for row in investigation["trials"]:
        _require_fields(row, trial=int, verdict=str, what_happened=str, evidence=list)
        number = row["trial"]
        if number in listed or number not in verdicts:
            raise ValueError("investigation contains a duplicate or unknown trial")
        if row["verdict"] != verdicts[number]:
            raise ValueError(f"investigation verdict does not match receipt for trial {number}")
        listed.add(number)
    if listed != verdicts.keys():
        raise ValueError("investigation must list every receipt trial for the case")
    for row in investigation["differences"]:
        _require_fields(row, claim=str, evidence=list)
    first = investigation["first_wrong_step"]
    _require_fields(first, stage=str, claim=str, evidence=list)
    for row in investigation["hypotheses"]:
        _require_fields(row, stage=str, claim=str, supporting=list, contradicting=list,
                        disproved_by=str)
    if any(row["stage"] not in _STAGES for row in [first, *investigation["hypotheses"]]):
        raise ValueError("invalid investigation stage")
    if any(not isinstance(pointer, str) for pointer in investigation["code_pointers"]):
        raise ValueError("investigation code pointers must be strings")

    def validate(value: Any, trial: int | None = None) -> None:
        if isinstance(value, list):
            for item in value:
                validate(item, trial)
        elif isinstance(value, dict):
            if "trial" in value:
                trial = value["trial"]
                if type(trial) is not int or trial not in verdicts:
                    raise ValueError("invalid trial number")
            for key, item in value.items():
                if key not in {"evidence", "supporting", "contradicting"}:
                    validate(item, trial)
                    continue
                if not isinstance(item, list):
                    raise ValueError(f"{key} must be a list of event IDs")
                for ref in item:
                    cited_trial = trial
                    if isinstance(ref, dict):
                        cited_trial = ref.get("trial")
                        if (type(cited_trial) is not int
                                or (trial is not None and trial != cited_trial)):
                            raise ValueError("citation has an invalid trial")
                        ref = ref.get("event_id")
                    if (not isinstance(ref, str) or ref not in owners
                            or (cited_trial is not None and owners[ref] != cited_trial)):
                        raise ValueError("citation is missing from the cited trial")

    validate(investigation)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _markdown(identity: Row, trials: list[Row]) -> str:
    lines = [f"# Eval run {identity['run_id']}", f"Head `{identity['head']}`"]
    for trial in trials:
        lines.extend(("", f"## {trial['id']} ({trial['corpus']}) · {trial['behavior']}"))
        if not trial["timeline"]:
            reason = trial.get("validity_reason", "no bound events")
            lines.append(f"Trial evidence unavailable ({reason}).")
        for event in trial["timeline"]:
            payload = {key: value for key, value in event.items()
                       if key not in {"event_id", "ref", "kind"}}
            lines.append(f"- {event['ref']} {event['kind']} {_json(payload)}")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--case")
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--check", type=Path)
    args = parser.parse_args()
    try:
        identity, trials = _load(args.run_dir)
        if args.check is not None:
            investigation = json.loads(args.check.read_text(encoding="utf-8"))
            case = investigation["case"]
            if not isinstance(case, str) or (args.case is not None and args.case != case):
                raise ValueError("investigation case does not match the case filter")
            _check(investigation, identity, [(row, events) for row, events in trials
                                            if _case_name(row) == case])
            return 0
        selected = [{**row, "timeline": _timeline(events, full=args.full)}
                    for row, events in trials if args.case is None or _case_name(row) == args.case]
        if args.case is not None and not selected:
            raise ValueError("case not found in receipt")
        output = (_json({**identity, "trials": selected}) + "\n" if args.json
                  else _markdown(identity, selected))
        if args.out is None:
            print(output, end="")
        else:
            fd = os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                file.write(output)
    except (EvidenceError, OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"digest: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
