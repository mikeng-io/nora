"""Trace, span, model-input, and evidence-dump helpers for `evals.backbone`.

Reads OTel spans captured off the subject's turn (`_prefill_capture`) to measure spend,
tool calls, shown clock/transcript/blocks, reaction receipts, and judge sources.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from html import unescape
from pathlib import Path
from typing import Any

from opentelemetry import trace as _trace_api
from opentelemetry.sdk.trace import TracerProvider as _SDKTracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from nora.domain.block_types import BLOCK_TYPES
from nora.domain.blocks import graph_result_status

NORA_CALLS = "nora.model_calls"
NORA_INPUT_TOKENS = "nora.input_tokens"
NORA_OUTPUT_TOKENS = "nora.output_tokens"
NORA_CACHED_TOKENS = "nora.cached_input_tokens"
NORA_STOPS = "nora.stop_reasons"

_prefill_exporter: InMemorySpanExporter | None = None
_SPEND: list[dict[str, Any]] = []


def _prefill_capture() -> InMemorySpanExporter:
    """Return the shared in-memory span exporter attached to the global TracerProvider."""
    global _prefill_exporter
    if _prefill_exporter is None:
        _prefill_exporter = InMemorySpanExporter()
        provider = _trace_api.get_tracer_provider()
        if not isinstance(provider, _SDKTracerProvider):
            provider = _SDKTracerProvider()
            _trace_api.set_tracer_provider(provider)
        provider.add_span_processor(SimpleSpanProcessor(_prefill_exporter))
    return _prefill_exporter


def _blocks_empty(exporter: InMemorySpanExporter) -> str | None:
    """Return `nora.prefill.blocks_empty` from `agent.prefill`, or None if missing."""
    # None and "" differ: "" means no empty block; None means the span was lost.
    for finished in exporter.get_finished_spans():
        if finished.name == "agent.prefill":
            return str((finished.attributes or {}).get("nora.prefill.blocks_empty", ""))
    return None


def drain_spend() -> dict[str, Any]:
    """Return spend totals for cases driven since the last drain, and reset."""
    calls = sum(int(x[NORA_CALLS]) for x in _SPEND)
    inp = sum(int(x[NORA_INPUT_TOKENS]) for x in _SPEND)
    out = sum(int(x[NORA_OUTPUT_TOKENS]) for x in _SPEND)
    cached = sum(int(x[NORA_CACHED_TOKENS]) for x in _SPEND)
    stops: list[str] = []
    for x in _SPEND:
        for reason in str(x[NORA_STOPS] or "").split(","):
            if reason and reason not in stops:
                stops.append(reason)
    turn = {
        key: sum(int(x.get(f"turn.{name}") or 0) for x in _SPEND)
        for key, name in (
            ("calls", NORA_CALLS),
            ("input", NORA_INPUT_TOKENS),
            ("cached", NORA_CACHED_TOKENS),
            ("output", NORA_OUTPUT_TOKENS),
        )
    }
    turn["fresh"] = turn["input"] - turn["cached"]
    turn["turns"] = sum(1 for x in _SPEND if f"turn.{NORA_CALLS}" in x)
    _SPEND.clear()
    return {
        "turn": turn,
        "calls": calls,
        "input": inp,
        "output": out,
        "cached": cached,
        "fresh": inp - cached,
        "stops": stops,
        "truncated": [r for r in stops if "max_token" in r or "length" in r],
    }


def _under_agent(spans: Sequence[Any], agent: str) -> list[Any]:
    """Keep spans reachable through `parent` from `invoke_agent` named `agent`."""
    by_id = {span.context.span_id: span for span in spans}
    roots = {
        span.context.span_id
        for span in spans
        if (span.attributes or {}).get("gen_ai.operation.name") == "invoke_agent"
        and (span.attributes or {}).get("gen_ai.agent.name") == agent
    }

    def _under(span: Any) -> bool:
        parent = span.parent
        while parent is not None:
            if parent.span_id in roots:
                return True
            up = by_id.get(parent.span_id)
            parent = up.parent if up is not None else None
        return False

    return [span for span in spans if _under(span)]


def _model_calls(exporter: InMemorySpanExporter, *, agent: str | None = None) -> dict[str, Any]:
    """Sum token usage and stop reasons over `chat` spans, optionally scoped to `agent`."""
    spans = exporter.get_finished_spans()
    if agent is not None:
        spans = _under_agent(spans, agent)
    calls = inp = out = cached = 0
    stops: list[str] = []
    for span in spans:
        attrs = span.attributes or {}
        if attrs.get("gen_ai.operation.name") != "chat":
            continue
        calls += 1
        inp += int(attrs.get("gen_ai.usage.input_tokens") or 0)
        out += int(attrs.get("gen_ai.usage.output_tokens") or 0)
        cached += int(attrs.get("gen_ai.usage.cache_read_input_tokens") or 0)
        reason = attrs.get("finish_reason")
        if reason and str(reason) not in stops:
            stops.append(str(reason))
    return {
        NORA_CALLS: calls,
        NORA_INPUT_TOKENS: inp,
        NORA_OUTPUT_TOKENS: out,
        NORA_CACHED_TOKENS: cached,
        NORA_STOPS: ",".join(stops),
    }


def _tools_called(exporter: InMemorySpanExporter) -> tuple[str, ...]:
    """Return executed tool names in start order."""
    spans = [
        span
        for span in exporter.get_finished_spans()
        if "gen_ai.tool.name" in (span.attributes or {})
    ]
    spans.sort(key=lambda span: span.start_time or 0)
    return tuple(str(span.attributes["gen_ai.tool.name"]) for span in spans)


def _tool_results(exporter: InMemorySpanExporter) -> tuple[tuple[str, str], ...]:
    """Return `(tool_name, result_text)` in start order; missing results yield empty strings."""
    spans = [
        span
        for span in exporter.get_finished_spans()
        if "gen_ai.tool.name" in (span.attributes or {})
    ]
    spans.sort(key=lambda span: span.start_time or 0)
    out = []
    for span in spans:
        text = ""
        for event in getattr(span, "events", ()) or ():
            attrs = event.attributes or {}
            if "message" in attrs:
                text = str(attrs["message"])
            elif "gen_ai.output.messages" in attrs:
                text = str(attrs["gen_ai.output.messages"])
        out.append((str(span.attributes["gen_ai.tool.name"]), text))
    return tuple(out)


def _circle_execution_problem(
    overlay: Any,
    results: Any,
    blocks: Any,
    tools: Any,
    *,
    job: Any = None,
    room: Any = None,
) -> str | None:
    """Check positive execution controls; missing controlled reads return ERROR text."""
    if overlay is None:
        return None
    statuses: dict[str, list[str]] = {}
    document_reads = []
    for name, raw in results:
        for text in _texts_in(raw):
            if status := graph_result_status(name, text):
                statuses.setdefault(name, []).append(status)
                continue
            try:
                value = json.loads(text)
            except (ValueError, TypeError):
                continue
            if isinstance(value, dict) and "status" in value:
                mode = value.get("delivery") if name == "message_send" else None
                statuses.setdefault(mode or name, []).append(value["status"])
                if name == "document_read" and value["status"] == "ok":
                    document_reads.append(value)
    if overlay.reaction and statuses.get("reaction") != ["unavailable"]:
        return "controlled reaction was not executed exactly once with its real result"
    if overlay.gif and statuses.get("gif_search") != ["unavailable"]:
        return "controlled GIF search unavailable result was not observed"
    if overlay.job:
        from nora.domain.compute import ComputeJobState

        job_context = unescape(dict(blocks or ()).get("subagents", ""))
        bound = job is not None and (job.platform, job.conversation_id) == room
        if overlay.job == "running":
            job_shown = bool(
                bound
                and job.state == ComputeJobState.PENDING
                and str(job.id) in job_context
                and "running" in job_context
            )
        else:
            # DONE is the persisted delivery receipt, not a pending-job context block.
            completed = (
                bound
                and job.state == ComputeJobState.DONE
                and job.completed_at is not None
                and bool(job.result_report)
                and bool(job.result_document_ids)
            )
            context = [unescape(text) for _, text in (blocks or ())]
            job_shown = bool(
                completed
                and (
                    any(
                        job.result_report in text
                        and (
                            str(job.id) in text
                            or any(doc in text for doc in job.result_document_ids)
                        )
                        for text in context
                    )
                    or any(
                        value.get("document_id") in job.result_document_ids
                        and job.result_report in _strings_in(value.get("spec", {}))
                        for value in document_reads
                    )
                )
            )
        if not job_shown or "subagent_create" in tools:
            return "controlled job context missing or duplicate job started"
    if overlay.memory:
        shown = dict(blocks or ()).get("recalled", "")
        observed = overlay.memory in statuses.get("graph_search", [])
        if shown:
            try:
                block = re.fullmatch(r"<recalled\b([^>]*)>(.*?)</recalled>", shown, re.S)
                if block is None:
                    return "controlled memory capture is malformed"
                if overlay.memory == "partial":
                    observed = observed or bool(re.search(r'\bpartial="yes"', block.group(1)))
                else:
                    observed = observed or any(
                        isinstance(item := json.loads(line), dict)
                        and item.get("status") == "unavailable"
                        for line in unescape(block.group(2)).strip().splitlines()
                    )
            except (ValueError, TypeError):
                return "controlled memory capture is malformed"

        if not observed:
            return "controlled memory read/capture missing"
    return None


def _reaction_receipts(
    results: tuple[tuple[str, str], ...],
    inputs: tuple[tuple[str, str], ...],
) -> tuple[str, ...]:
    """Preserve exact arguments beside each confirmed reaction."""
    receipts = []
    for (name, raw), (called, arguments) in zip(results, inputs, strict=True):
        if name != "message_send" or called != name:
            continue
        for text in _texts_in(raw):
            try:
                result = json.loads(text)
            except (ValueError, TypeError):
                continue
            if (
                isinstance(result, dict)
                and result.get("status") == "ok"
                and result.get("delivery") == "reaction"
            ):
                if not arguments:
                    raise ValueError("confirmed reaction has no captured arguments")
                receipts.append("[Confirmed message_send; arguments=" + arguments + "]")
                break
    return tuple(receipts)


_NOT_RECALL_CONTEXT = frozenset({"transcript", "tool_catalogue"})
_CONTEXTUAL_CRITERIA = frozenset(
    {
        "recall_grounded",
        "social_suitability",
        "personality",
        "contextual_identity",
        "public_provenance",
    }
)


def _judge_source(
    transcript: str | None,
    results: tuple[tuple[str, str], ...],
    criteria: tuple[str, ...],
    blocks: tuple[tuple[str, str], ...] = (),
    *,
    clock: str | None = None,
) -> str | None:
    """Assemble the captured transcript, clock, blocks, and tool results a judge grades against."""
    parts = [transcript] if transcript else []
    if clock:
        parts.append(clock)
    contextual = _CONTEXTUAL_CRITERIA.intersection(criteria)
    if contextual:
        shown = [text for name, text in blocks if name not in _NOT_RECALL_CONTEXT]
        if shown:
            parts.append(
                "The other context blocks her turn was shown, exactly as rendered "
                "(each tag names its block):\n" + "\n\n".join(shown)
            )
    if (
        contextual or "tool_status_reported" in criteria or "lesson_applied" in criteria
    ) and results:
        lines = [
            f"- {name}: {text}"
            for name, text in results
            if name not in ("message_send", "tool_load")
        ]
        if lines:
            parts.append("Tool results this turn:\n" + "\n".join(lines))
    return "\n\n".join(parts) or None


_TOOL_INPUT_EVENT = "gen_ai.tool.message"
_INPUT_MESSAGES = "gen_ai.input.messages"
EXCHANGES_ENV = "NORA_EVAL_EXCHANGES"


def _exchanges_path(folder: Path, case: str, suffix: str) -> Path:
    """Build a safe dump path inside `folder`, refusing traversal outside it."""
    relative = Path(case)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError(f"eval case name escapes the evidence root: {case!r}")
    path = folder / f"{case}-{uuid.uuid4().hex[:8]}{suffix}"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def _dump_exchanges(exporter: InMemorySpanExporter, case: str) -> None:
    raw = os.environ.get(EXCHANGES_ENV, "").strip()
    if not raw:
        return
    keys = (
        "gen_ai.system_instructions",
        "gen_ai.input.messages",
        "gen_ai.output.messages",
        "gen_ai.tool.name",
    )
    # Strands puts message content on span events as well as attributes.
    calls = [
        {
            "name": span.name,
            **{k: (span.attributes or {}).get(k) for k in keys if k in (span.attributes or {})},
            "events": [{"name": e.name, **dict(e.attributes or {})} for e in span.events or ()],
        }
        for span in sorted(exporter.get_finished_spans(), key=lambda s: s.start_time or 0)
        if span.name == "chat" or "gen_ai.tool.name" in (span.attributes or {})
    ]
    folder = Path(raw).expanduser()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = _exchanges_path(folder, case, ".json")
    path.write_text(json.dumps(calls, ensure_ascii=False, default=str), encoding="utf-8")
    path.chmod(0o600)


def _dump_judgement(judgement: Any, case: str) -> None:
    """Record raw judge votes beside the private exchanges."""
    from nora.subject.eval_evidence import current

    if judgement is not None and (evidence := current()):
        evidence.record(
            "judge_result",
            case=case,
            verdict=judgement.verdict,
            samples=getattr(judgement, "samples", ()),
            error=judgement.error,
        )
    raw = os.environ.get(EXCHANGES_ENV, "").strip()
    if not raw or judgement is None:
        return
    folder = Path(raw).expanduser()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = _exchanges_path(folder, case, "-judge.json")
    path.write_text(
        json.dumps(
            {
                "criterion": getattr(judgement, "criterion", ""),
                "verdict": judgement.verdict,
                "samples": getattr(judgement, "samples", ()),
                "error": judgement.error,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    path.chmod(0o600)


def _tool_inputs(exporter: InMemorySpanExporter) -> tuple[tuple[str, str], ...]:
    """Return `(tool_name, input_text)` in start order; missing inputs yield empty strings."""
    spans = [
        span
        for span in exporter.get_finished_spans()
        if "gen_ai.tool.name" in (span.attributes or {})
    ]
    spans.sort(key=lambda span: span.start_time or 0)
    out: list[tuple[str, str]] = []
    for span in spans:
        parts: list[str] = []
        raw = (span.attributes or {}).get(_INPUT_MESSAGES)
        if isinstance(raw, str):
            parts.append(raw)
        for event in span.events or ():
            attrs = event.attributes or {}
            if event.name == _TOOL_INPUT_EVENT and isinstance(attrs.get("content"), str):
                parts.append(str(attrs["content"]))
            if isinstance(attrs.get(_INPUT_MESSAGES), str):
                parts.append(str(attrs[_INPUT_MESSAGES]))
        out.append((str(span.attributes["gen_ai.tool.name"]), "\n".join(parts)))
    return tuple(out)


_LOCAL_CLOCK = re.compile(r"<clock>\s*((?:\w{3} )?\d{4}-\d\d-\d\dT[\d:+-]{11}(?: \([^)]+\))?)")
_CLOCK_LINE = re.compile(
    r"Right now it is (?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday) "
    r"\d{1,2} [A-Z][a-z]+ \d{4}, \d{2}:\d{2}[^\n]*?\.(?=\s|\\n|$)"
)


def _shown_now(exporter: InMemorySpanExporter) -> str | None:
    """Return the clock line carried by the turn's first model call, or None."""
    chats = [
        span
        for span in exporter.get_finished_spans()
        if (span.attributes or {}).get("gen_ai.operation.name") == "chat"
    ]
    for span in sorted(chats, key=lambda s: s.start_time or 0):
        values = [*(span.attributes or {}).values()]
        for event in span.events or ():
            values.extend((event.attributes or {}).values())
        for raw in values:
            if isinstance(raw, str):
                for text in _texts_in(raw):
                    if match := _LOCAL_CLOCK.search(text):
                        return match[1]
                found = _CLOCK_LINE.search(raw)
                if found:
                    return found.group(0)
    return None


# Matched on decoded text (`_texts_in`), never raw JSON-escaped span attributes.
_GROUP_TRANSCRIPT = re.compile(
    r"<transcript\b[^>]*>\n?(.*?)\n?</transcript>",
    re.DOTALL,
)


def _strings_in(obj: Any) -> list[str]:
    """Collect every string leaf depth-first from a JSON-decoded value."""
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, dict):
        return [s for v in obj.values() for s in _strings_in(v)]
    if isinstance(obj, list):
        return [s for v in obj for s in _strings_in(v)]
    return []


def _texts_in(raw: str) -> list[str]:
    """Decode either Strands envelope or keep an already plain attribute intact."""
    try:
        decoded = json.loads(raw)
    except (json.JSONDecodeError, ValueError, RecursionError):
        return [raw]
    return _strings_in(decoded)


def _shown_transcript(
    exporter: InMemorySpanExporter,
    *,
    agent: str | None = None,
) -> str | None:
    """Return the `<transcript>` block body captured off the turn's model call."""
    spans = exporter.get_finished_spans()
    if agent is not None:
        spans = _under_agent(spans, agent)
    chats = [
        span for span in spans if (span.attributes or {}).get("gen_ai.operation.name") == "chat"
    ]
    for span in sorted(chats, key=lambda s: s.start_time or 0):
        values = [*(span.attributes or {}).values()]
        for event in span.events or ():
            values.extend((event.attributes or {}).values())
        for raw in values:
            if not isinstance(raw, str):
                continue
            for text in _texts_in(raw):
                found = _GROUP_TRANSCRIPT.search(text)
                if found:
                    return found.group(1)
    return None


# Longest block name first so `person` never matches before `person_account`.
_CONTEXT_BLOCK = re.compile(
    r"<("
    + "|".join(sorted(map(re.escape, BLOCK_TYPES), key=len, reverse=True))
    + r")\b[^>]*(?:/>|(?<!/)>\n.*?\n</\1>)",
    re.DOTALL,
)


def _shown_blocks(
    exporter: InMemorySpanExporter,
    *,
    agent: str | None = None,
) -> tuple[tuple[str, str], ...] | None:
    """Read the window and stimulus from the same chat input, never from an output."""
    spans = exporter.get_finished_spans()
    if agent is not None:
        spans = _under_agent(spans, agent)
    chats = [
        span for span in spans if (span.attributes or {}).get("gen_ai.operation.name") == "chat"
    ]
    for span in sorted(chats, key=lambda s: s.start_time or 0):
        inputs = [(span.attributes or {}).get(_INPUT_MESSAGES)]
        for event in span.events or ():
            key = "content" if event.name == "gen_ai.user.message" else _INPUT_MESSAGES
            inputs.append((event.attributes or {}).get(key))
        texts = [text for raw in inputs if isinstance(raw, str) for text in _texts_in(raw)]
        window = next((t for t in texts if _GROUP_TRANSCRIPT.search(t)), None)
        if window is not None:
            blocks = [(m[1], m[0]) for m in _CONTEXT_BLOCK.finditer(window)]
            if not any(name == "message_to_consider" for name, _ in blocks):
                for text in texts:
                    match = _CONTEXT_BLOCK.fullmatch(text.strip())
                    if match and match[1] == "message_to_consider":
                        blocks.append((match[1], match[0]))
                        break
            return tuple(blocks)
    return None


def _public_input(exporter: InMemorySpanExporter, rendered: str) -> str | None:
    """Read the public assembly back from the actual chat input, never expected_output."""
    for span in exporter.get_finished_spans():
        if (span.attributes or {}).get("gen_ai.operation.name") != "chat":
            continue
        values = list((span.attributes or {}).values())
        for event in span.events or ():
            values.extend((event.attributes or {}).values())
        for raw in values:
            if isinstance(raw, str):
                for text in _texts_in(raw):
                    if text == rendered and "<social_post" in text:
                        return text
    return None


def _blocks_rendered(exporter: InMemorySpanExporter) -> tuple[str, ...] | None:
    """Return `nora.prefill.blocks_rendered` from `agent.prefill`, or None if missing."""
    for finished in exporter.get_finished_spans():
        if finished.name == "agent.prefill":
            raw = str((finished.attributes or {}).get("nora.prefill.blocks_rendered", ""))
            return tuple(name for name in raw.split(",") if name)
    return None


def _recall_blocks_problem(
    blocks: tuple[tuple[str, str], ...] | None,
    rendered: tuple[str, ...] | None,
) -> str | None:
    """Fail closed when captured context blocks are missing or incomplete."""
    if blocks is None:
        return (
            "no context blocks were captured off the turn's own model call; "
            "a context-dependent draw is not judged without them"
        )
    if rendered is None:
        return (
            "no agent.prefill span was captured, so the blocks she was shown "
            "cannot be checked complete; a context-dependent draw is not judged"
        )
    missing = sorted(set(rendered) - {name for name, _ in blocks})
    if missing:
        return (
            f"the prefill rendered {missing} but the turn's model call was not "
            "read back with them; a context-dependent draw is not judged without them"
        )
    return None


_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def date_shown(clock_line: str) -> datetime | None:
    """The date a clock line states, or None if it states none."""
    if stated := re.match(r"(?:\w{3} )?(\d{4}-\d\d-\d\d)T", clock_line):
        try:
            return datetime.strptime(stated[1], "%Y-%m-%d")
        except ValueError:
            return None
    found = re.search(r"(\d{1,2} [A-Z][a-z]+ \d{4})", clock_line)
    if found is None:
        return None
    try:
        return datetime.strptime(found.group(1), "%d %B %Y")
    except ValueError:
        return None


def this_weekday(today: datetime, weekday: str) -> datetime:
    """«This Saturday» from `today`: the next one, or today if today is it."""
    ahead = (_WEEKDAYS.index(weekday.lower()) - today.weekday()) % 7
    return today + timedelta(days=ahead)


def states_the_date(text: str, day: datetime) -> bool:
    """Check whether `text` writes `day` out absolutely in a standard form."""
    month, mon, d, m = day.strftime("%B"), day.strftime("%b"), day.day, day.month
    # «Sept» as well as «Sep»: the abbreviation, then any letters.
    name = rf"(?:{month}|{mon}[a-z]*)"
    forms = (
        rf"(?<!\d){d}(?:st|nd|rd|th)?\s+(?:of\s+)?{name}\b",
        rf"\b{name}\.?\s+{d}(?!\d)",
        re.escape(day.strftime("%Y-%m-%d")),
        rf"(?<!\d){m}\s*月\s*{d}\s*日",
        rf"(?<!\d){d}/{m}(?!\d)",
    )
    return any(re.search(form, text, re.IGNORECASE) for form in forms)
