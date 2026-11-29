"""The SDK-native spine — layers 3 and 4, and nothing else.

The basis: the evaluation suite IS
`strands-agents-evals`. Layer 1 (corpus, harness, report, caching) and layer 2
(content grading) are the SDK's and are not written here. This module holds
only what no SDK can supply:

- **layer 3, the subject** — `nora_task`, which obtains the deployed Nora,
  isolates the case, drives one entry point, and *never raises*;
- **layer 4, the absence** — `AbsenceGrader`, because many cases expect
  her to say nothing and every built-in evaluator judges `actual_output`.

**THE ERROR CHANNEL, and why it is where it is.** In the installed SDK
(1.0.3) `Experiment._run_task_async` reads exactly five keys off a task's dict
— `output`, `trajectory`, `interactions`, `environment_state`, `input`. A
`metadata` key is **silently dropped** (the `metadata` on the `EvaluationData`
is the CASE's, never the task's), so a failure reason cannot ride there.
`environment_state` is the surviving channel and is what `NORA_*` below rides
in.

**Why the task must never raise.** `Experiment._worker` wraps the task in
`except Exception` and writes `test_pass=False, score=0` for **every evaluator
in the list, calling none of them**. An exception therefore arrives at the
report dressed as a considered FAIL, which is rule 3 (*ERROR is not FAIL and is
never PASS*) broken by the library rather than by us. So every failure is
caught here, scrubbed, and returned as data.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import os
import re
import shutil
import tempfile
import tomllib
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from opentelemetry import trace as _trace_api
from opentelemetry.sdk.trace import TracerProvider as _SDKTracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from strands_evals import Case
from strands_evals.evaluators.evaluator import Evaluator
from strands_evals.types.evaluation import (
    EnvironmentState,
    EvaluationData,
    EvaluationOutput,
)

from evals import pseudonyms
from evals.measurement import PROTOCOL, Measurement
from evals.outcome import ERROR, FAIL, PASS, REVIEW
from evals.recall import recall_facts
from evals.services import outcome_with_budget_error, recording_for
from evals.situation import (
    deployment_handles,
    deployment_networks,
    facts,
    shown_where,
    varied_transport,
)
from evals.terminal import safe_print as print
from nora.domain.block_types import BLOCK_TYPES
from nora.subject import (
    SNAPSHOT_KEYS,
    IndexCache,
    SubjectSpec,
    index_sandbox,
    journey_initial_state,
    new_run_id,
    obtain,
    restored_room,
    sandbox_as_of,
    sandbox_database,
    sandbox_from_snapshot,
    seed_documents,
)
from nora.subject.effect_capture import subject_effects
from nora.subject.eval_evidence import EvidenceError
from nora.subject.obtain import RoomNotInPolicyError, surface_tool_names
from nora.subject.recorded_services import RecordedServices
from nora.subject.transport import held_states

#: Names carried on `environment_state`. A reader must key on these, never on
#: `test_pass`, which is a `bool` and cannot hold the third answer.
NORA_ERROR = "nora.error"
NORA_EFFECTS = "nora.effects"
NORA_TOKEN = "nora.outcome_token"  # noqa: S105 — an outcome token, not a credential
NORA_SAID = "nora.said_count"
NORA_DELIVERY = "nora.delivery"
#: `Outcome.admitted` — `bool` for the `gate` entry point, `None` for every
#: other one (`evals/rebuilt/domain.py`'s own docstring: "both answer *was she
#: admitted* and *what did the room hear*, and the gate simply never reaches
#: the second"). Carried separately from `NORA_SAID` because `gate()` never
#: writes room speech at all — `AbsenceGrader` reading only `NORA_SAID` would
#: grade EVERY `gate` case as silence, verdict ignored.
NORA_ADMITTED = "nora.admitted"
#: `nora.agent.prefill.build_prefill`'s own `nora.prefill.blocks_empty`
#: attribute (a comma-joined list of block names whose body was empty),
#: carried through unmapped. `StrandsInMemorySessionMapper` (what
#: `TracedHandler` uses) drops any span whose `gen_ai.operation.name` is not
#: `chat`/`execute_tool`/`invoke_agent` — a Nora plumbing span like
#: `agent.prefill` never survives into a `Session`, mapped or not. So the
#: "blocks she needs were rendered non-empty" check reads the raw span directly via
#: `_prefill_capture()` rather than through the SDK's trajectory machinery —
#: the property in question is what `build_prefill` assembled, not anything
#: shaped like a model turn. Empty string for every entry point that never
#: calls `build_prefill` (`gate`, `dreamer`).
NORA_BLOCKS_EMPTY = "nora.blocks_empty"
#: What the SUBJECT's turn spent, read off the model-call spans this process
#: already captures for `agent.prefill` — NOT from an external collector.
#:
#: Eval runs force `[obs.tracing]` off, deliberately: a run's spans would land
#: in the deployment's own collector beside real ones. The cost of that is that
#: a truncated call is invisible, so the only way to ask "cut off at what?"
#: would be to change a ceiling and re-run. Reading the numbers HERE
#: needs no second Langfuse project, no credential, and cannot pollute
#: anything: `_prefill_capture()` already attaches an in-memory exporter to
#: this process's own provider, and Strands puts `gen_ai.usage.*` and
#: `finish_reason` on every model-call span.
#:
#: These describe the FIRST drive and exclude the judge, which is eval-layer
#: cost rather than the subject's.
NORA_CALLS = "nora.model_calls"
NORA_INPUT_TOKENS = "nora.input_tokens"
NORA_OUTPUT_TOKENS = "nora.output_tokens"
NORA_CACHED_TOKENS = "nora.cached_input_tokens"
#: Every distinct `finish_reason` the turn's calls reported, comma-joined.
#: `max_tokens` here is the truncation, named rather than inferred.
NORA_STOPS = "nora.stop_reasons"
#: Every tool the turn EXECUTED, in the order it ran — read off Strands'
#: `execute_tool` spans (`gen_ai.tool.name`), which is what the SDK itself
#: records, not what the reply claims. S2 routing (`ToolRouteGrader`) reads
#: this. A tuple, never `None` on a turn that ran: an empty tuple is a turn
#: that called nothing, which is a routing answer too.
NORA_TOOLS = "nora.tools_called"
#: What each executed tool RETURNED, in order, as `(name, text)`: read off the
#: `gen_ai.choice` event Strands puts on every `execute_tool` span. The
#: reporting criterion (`tool_status_reported`) grades the reply against these,
#: so the judge sees the result she saw, not a description of it.
NORA_TOOL_RESULTS = "nora.tool_results"
#: What each executed tool was CALLED WITH: `(name, input)` per call, in the
#: order they ran, the input as Strands serialised it onto the same
#: `execute_tool` span. `ToolRouteGrader` reads it for a case that grades an
#: argument (`metadata.args_include` / `args_exclude` / `args_date`), because
#: routing alone cannot tell «drew herself with her reference» from «drew an
#: empty room»: both are one `generate_image` call.
NORA_TOOL_INPUTS = "nora.tool_inputs"
NORA_REACTIONS = "nora.reaction_receipts"
#: The clock line the turn was shown (`nora.agent.prefill._now_line`), read
#: back off the first model call. A case that grades a date she had to work
#: out («this Saturday») is graded against the date SHE was given, not the
#: grader's own clock, which may be a different day by the time it runs.
NORA_SHOWN_NOW = "nora.shown_now"
#: What the model was TOLD about where she is on this draw, read back off the
#: first model call's own messages (`evals.situation.shown_where`):
#: `<presence>…</presence>`, `_where_line`'s sentence on a build without it,
#: or `None`. Carried on every draw so a before/after measurement proves its
#: arms differ from the run itself, not from a reading of the code.
NORA_SHOWN_WHERE = "nora.shown_where"
#: The transport tier as the sandbox HELD it (`nora.subject.transport`),
#: `{network: state}`, or `None` on a build with no `<presence>` reader —
#: where there is nothing to hold and the prompt carries no transport state.
NORA_TRANSPORT = "nora.transport_held"
NORA_MODE = "nora.mode"
NORA_BEHAVIOR = "nora.behavior"
#: The autonomous-journey entry's retained canonical verdict (`report.json`'s
#: own `status`, never re-derived) and the same run's private output
#: directory, where `report.json`/`report.html` and frozen `wake-*` live.
NORA_JOURNEY = "nora.journey_status"
NORA_JOURNEY_REPORT = "nora.journey_report"
NORA_JUDGED = "nora.judged"
NORA_JUDGED_WHY = "nora.judged_why"

#: This process's run: it names the private blank templates a run builds and
#: stamps its position receipts. Two arms run as two processes and so never
#: share one.
RUN_ID = new_run_id()

#: One case's drive budget. `run_evaluations` runs `task` through
#: `asyncio.to_thread` and can abandon that future when the failed case's
#: worker is cancelled — the executor thread's `asyncio.run` keeps going,
#: and a drive suspended inside `async with IsolatedServices` would hold
#: the process-global guard forever. The bound cancels the coroutine so
#: `__aexit__` runs and the guard unwinds, budget + close budget at worst.
_DRIVE_BUDGET = 600

#: The three verdicts, carried in `EvaluationOutput.label`.
#:
#: `test_pass` is a `bool`, so ERROR has nowhere else to go. Every aggregation
#: MUST read `label` and MUST NOT read `test_pass` alone: an ERROR sets
#: `test_pass=False` only because the field is not optional, and counting it as
#: a failure is the substitution this whole bundle exists to refuse.

def state_of(data: EvaluationData, name: str) -> Any:
    """One named value off `actual_environment_state`, or `None`."""
    for entry in data.actual_environment_state or ():
        if entry.name == name:
            return entry.state
    return None


def scrub(text: str, secret: str) -> str:
    """Take the DSN out of an exception string.

    The SDK writes `reason: f"An error occurred: {e}"` verbatim into the report
    and into anything `to_file()` writes, with no hook between the raise and
    the row. An asyncpg or migration failure carries the password, so this runs
    before any text leaves the task.
    """
    return text.replace(secret, "<dsn>") if secret else text


async def _close(subject: Any) -> None:
    """Release dependencies through the subject's production shutdown owner."""
    await subject.aclose()


_prefill_exporter: InMemorySpanExporter | None = None


def _prefill_capture() -> InMemorySpanExporter:
    """The in-memory exporter `_drive()` reads `agent.prefill` off.

    Independent of `strands_evals.TracedHandler`/`StrandsEvalsTelemetry` on
    purpose: those exist to produce a `Session`, and a Nora plumbing span
    (`nora.obs.tracing.span("agent.prefill", ...)`) is dropped by
    `StrandsInMemorySessionMapper` before a `Session` ever sees it (it isn't
    `chat`/`execute_tool`/`invoke_agent`). This reads the RAW span instead.

    OTel's global `TracerProvider` may be set only once per process
    (`set_tracer_provider` no-ops with a warning on a second real one) — but
    this DOES coexist with `TracedHandler` in the same process, in either
    construction order: whichever runs first keeps the real provider,
    `add_span_processor` is additive rather than replacing, and
    `StrandsEvalsTelemetry.__init__` falls back to
    `trace_api.get_tracer_provider()` when its own `set_tracer_provider`
    call is refused — so both exporters end up attached to the ONE shared
    provider and both receive every span. This holds in either
    construction order (`_prefill_capture()` first or `TracedHandler()` first).
    """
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
    """`nora.prefill.blocks_empty` off the `agent.prefill` span, or `None` if
    no such span was captured at all.

    **`None` and `""` are different facts, and must not be collapsed**:
    `""` means "a span was captured and no
    block was empty" — a real PASS-worthy fact. No span at all means
    `build_prefill` never ran, OR ran but the span was lost (provider
    ordering, a sampler, the entry point never calls it at all —
    `gate`/`dreamer`) — an ungradable fact. `ContextGrader` reading both as
    "nothing was empty" would turn every one of those failure modes into a
    silent PASS, exactly the ERROR-as-PASS substitution this whole bundle
    exists to refuse.
    """
    for finished in exporter.get_finished_spans():
        if finished.name == "agent.prefill":
            return str((finished.attributes or {}).get("nora.prefill.blocks_empty", ""))
    return None


#: What every case driven in this process has spent, appended by `_drive`.
#:
#: A module-level accumulator and not a field on the report, because the SDK's
#: report does NOT carry `environment_state`: `Experiment` builds each row from
#: `result["case"]` alone, so the graders see the spend and the report never
#: does.
#:
#: Safe as process state for the reason `nora_task`'s own docstring already
#: gives: `TracedHandler` forces `max_workers=1`, so cases are driven one at a
#: time, in this process.
_SPEND: list[dict[str, Any]] = []

#: The graph surface's built sandbox indexes, for this run's later draws
#: (`nora.subject.sandbox_index.IndexCache`).
_INDEX_CACHE = IndexCache()


def drain_spend() -> dict[str, Any]:
    """Totals for the cases driven since the last drain, and reset.

    Drained per corpus rather than accumulated for the run, so a corpus's
    line describes that corpus.
    """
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
        for key, name in (("calls", NORA_CALLS), ("input", NORA_INPUT_TOKENS),
                          ("cached", NORA_CACHED_TOKENS), ("output", NORA_OUTPUT_TOKENS))
    }
    turn["fresh"] = turn["input"] - turn["cached"]
    turn["turns"] = sum(1 for x in _SPEND if f"turn.{NORA_CALLS}" in x)
    _SPEND.clear()
    return {
        "turn": turn,
        "calls": calls, "input": inp, "output": out, "cached": cached,
        "fresh": inp - cached, "stops": stops,
        # NAMED, not inferred: a `max_tokens` finish reason is the truncation.
        "truncated": [r for r in stops if "max_token" in r or "length" in r],
    }


def _under_agent(spans: Sequence[Any], agent: str) -> list[Any]:
    """Every span in `spans` reachable, through `parent`, from an
    `invoke_agent` span named `agent` — THIS TURN's own calls, without a
    background pass the same drive spawns under a DIFFERENT agent (the
    standing fold's) or under NO agent at all: the relevance gate's own
    model call (`nora.ingest.relevance_gate.RelevanceGate`, "never
    constructs an agent" by its own docstring) goes through
    `nora.agent.telemetry.start_raw_model_span` — the same `chat` span shape
    a real turn's call has, `gen_ai.operation.name == "chat"` included — but
    with no `invoke_agent` ancestor to match, so it is never "under" any
    named agent and this walk excludes it by construction rather than by
    guessing at a span name.

    Shared by `_model_calls` (spend, per-turn) and `_shown_transcript`
    (the rendered window, per-turn) — both need "this turn's own
    calls, not the drive's other passes or its other model users."
    """
    by_id = {span.context.span_id: span for span in spans}
    roots = {
        span.context.span_id for span in spans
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
    """What the model calls captured so far spent, and how they stopped.

    **One span per model call: `gen_ai.operation.name == "chat"`.** Counting
    every span carrying `gen_ai.usage.output_tokens` would be wrong: the
    enclosing `invoke_agent` span carries the AGENT's accumulated usage too, so
    every call would be counted twice and every agent's tokens once more on
    top. Matching the operation name is Strands' own convention
    (`_get_common_attributes`), not a span name.

    `agent`, when given, keeps only the calls made UNDER that agent's
    `invoke_agent` span (`_under_agent`) — the subject's own turn, without the
    background passes the same drive spawns. A per-TURN comparison is
    meaningless with them mixed in.
    """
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
        NORA_CALLS: calls, NORA_INPUT_TOKENS: inp, NORA_OUTPUT_TOKENS: out,
        NORA_CACHED_TOKENS: cached, NORA_STOPS: ",".join(stops),
    }


def _tools_called(exporter: InMemorySpanExporter) -> tuple[str, ...]:
    """The tools this turn executed, in start order (see `NORA_TOOLS`)."""
    spans = [
        span for span in exporter.get_finished_spans()
        if "gen_ai.tool.name" in (span.attributes or {})
    ]
    spans.sort(key=lambda span: span.start_time or 0)
    return tuple(str(span.attributes["gen_ai.tool.name"]) for span in spans)


def _tool_results(exporter: InMemorySpanExporter) -> tuple[tuple[str, str], ...]:
    """`(tool name, result text)` for each executed tool, in start order (see
    `NORA_TOOL_RESULTS`). A span whose result event is missing contributes
    `(name, "")`: an absent result is recorded as absent, never skipped."""
    spans = [
        span for span in exporter.get_finished_spans()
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
    overlay, results, blocks, tools, *, job=None, room=None,
) -> str | None:
    """Positive execution controls: a missing controlled read is ERROR, never silence PASS."""
    if overlay is None:
        return None
    statuses = {}
    document_reads = []
    for name, raw in results:
        for text in _texts_in(raw):
            try:
                value = json.loads(text)
            except (ValueError, TypeError):
                continue
            if isinstance(value, dict) and 'status' in value:
                statuses.setdefault(name, []).append(value['status'])
                if name == 'document_read' and value['status'] == 'ok':
                    document_reads.append(value)
    if overlay.reaction:
        expected = 'held_for_review' if overlay.reaction == 'held' else 'unavailable'
        if statuses.get('reaction_send') != [expected]:
            return 'controlled reaction was not executed exactly once with its real result'
        if overlay.reaction == 'held' and any(t in tools for t in ('send_reply', 'send_gif')):
            return 'held reaction was replaced with another medium'
    if overlay.gif and statuses.get('search_gifs') != ['unavailable']:
        return 'controlled GIF search unavailable result was not observed'
    if overlay.job:
        from html import unescape

        from nora.domain.compute import ComputeJobState

        job_context = unescape(dict(blocks or ()).get('subagents', ''))
        bound = job is not None and (job.platform, job.conversation_id) == room
        if overlay.job == 'running':
            job_shown = bool(bound and job.state == ComputeJobState.PENDING
                         and str(job.id) in job_context and 'running' in job_context)
        else:
            # DONE is the persisted delivery receipt, not a pending-job context block.
            completed = (bound and job.state == ComputeJobState.DONE
                         and job.completed_at is not None and bool(job.result_report)
                         and bool(job.result_document_ids))
            context = [unescape(text) for _, text in (blocks or ())]
            job_shown = bool(completed and (
                any(job.result_report in text
                    and (str(job.id) in text
                         or any(doc in text for doc in job.result_document_ids))
                    for text in context)
                or any(value.get('document_id') in job.result_document_ids
                       and job.result_report in _strings_in(value.get('spec', {}))
                       for value in document_reads)))
        if not job_shown or 'subagent_create' in tools:
            return 'controlled job context missing or duplicate job started'
    if overlay.memory:
        shown = dict(blocks or ()).get('recalled', '')
        from html import unescape
        observed = overlay.memory in statuses.get('memory_search', [])
        if shown:
            try:
                block = re.fullmatch(r'<recalled\b([^>]*)>(.*?)</recalled>', shown, re.S)
                if block is None:
                    return 'controlled memory capture is malformed'
                if overlay.memory == 'partial':
                    observed = observed or bool(re.search(r'\bpartial="yes"', block.group(1)))
                else:
                    observed = observed or any(
                        isinstance(item := json.loads(line), dict)
                        and item.get('status') == 'unavailable'
                        for line in unescape(block.group(2)).strip().splitlines())
            except (ValueError, TypeError):
                return 'controlled memory capture is malformed'

        if not observed:
            return 'controlled memory read/capture missing'
    return None


def _reaction_receipts(
    results: tuple[tuple[str, str], ...], inputs: tuple[tuple[str, str], ...],
) -> tuple[str, ...]:
    """Only an executed reaction's confirmed result is a response; never its name alone.

    Keep the captured arguments verbatim so the judge can assess emoji and target.
    These are sandbox tool receipts, not a claim of live platform delivery.
    """
    receipts = []
    for (name, raw), (called, arguments) in zip(results, inputs, strict=True):
        if name != "reaction_send" or called != name:
            continue
        for text in _texts_in(raw):
            try:
                result = json.loads(text)
            except (ValueError, TypeError):
                continue
            if isinstance(result, dict) and result.get("status") == "ok":
                if not arguments:
                    raise ValueError("confirmed reaction has no captured arguments")
                receipts.append("[Confirmed reaction_send; arguments=" + arguments + "]")
                break
    return tuple(receipts)


#: Blocks `_shown_blocks` captures that `_judge_source` does NOT add as
#: recall context: `transcript` is already the source's first part
#: (`_shown_transcript`), and `tool_catalogue` describes her tools rather than
#: holding any record of the group, so neither can support a recalled claim.
_NOT_RECALL_CONTEXT = frozenset({"transcript", "tool_catalogue"})
_CONTEXTUAL_CRITERIA = frozenset({
    "recall_grounded", "social_suitability", "personality",
    "contextual_identity", "public_provenance",
})


def _judge_source(transcript: str | None, results: tuple[tuple[str, str], ...],
                  criteria: tuple[str, ...],
                  blocks: tuple[tuple[str, str], ...] = (), *,
                  clock: str | None = None) -> str | None:
    """The source data a judge grades against — `transcript` is what
    `_shown_transcript` read back off the turn's own call, i.e. the window
    her turn actually rendered, never the whole seeded room. The tool
    results too when the case grades REPORTING (`tool_status_reported`),
    since that criterion is about what the results were worth.

    `blocks` (`_shown_blocks`) are the OTHER context blocks the same model
    call carried — notes, events, standing, culture, character… — and are
    read for recall, social suitability, personality and identity/provenance:
    claims about a situated role or remembered affair can be grounded in a
    rendered account outside the transcript. Other criteria retain their
    existing window-and-tool source.
    Never the doctrine: that is the system prompt, not a block, and the judge is
    handed it separately. The captured clock line is evidence too: it lives
    outside those blocks, but grounds the turn's date and time claims."""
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
    # `recall_grounded` too: «I couldn't check» is graded against what her
    # tools actually returned, so the judge has to see an `unavailable`.
    if (
        contextual or "tool_status_reported" in criteria or "lesson_applied" in criteria
    ) and results:
        lines = [f"- {name}: {text}" for name, text in results
                 if name not in ("send_reply", "load_tools")]
        if lines:
            parts.append("Tool results this turn:\n" + "\n".join(lines))
    return "\n\n".join(parts) or None


#: Where Strands puts a tool call's INPUT (`Tracer.start_tool_call_span`): the legacy
#: convention emits a `gen_ai.tool.message` event whose `content` is the serialised input; the
#: latest one records `gen_ai.input.messages` as an event or a span attribute. The call's
#: OUTPUT goes under other names, so a result's `note` is never read as something she passed.
_TOOL_INPUT_EVENT = "gen_ai.tool.message"
_INPUT_MESSAGES = "gen_ai.input.messages"



#: A private directory on the deploy host (never a checkout): when set, each draw's
#: model calls (system, input, output) are written there so a FAIL can be read, not
#: re-drawn. Unset by default; nothing is written and nothing is printed.
EXCHANGES_ENV = "NORA_EVAL_EXCHANGES"


def _exchanges_path(folder: Path, case: str, suffix: str) -> Path:
    """The case's dump file inside `folder`. A case name may carry a namespace
    (`probe/standing`), kept as a subpath of the root; an absolute or `..` name
    would write outside the private root, so it is refused, not relocated."""
    import uuid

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
    keys = ("gen_ai.system_instructions", "gen_ai.input.messages", "gen_ai.output.messages",
            "gen_ai.tool.name")
    # Strands puts message content on span EVENTS as well as attributes (see `_tool_inputs`).
    calls = [
        {"name": span.name, **{k: (span.attributes or {}).get(k) for k in keys
                               if k in (span.attributes or {})},
         "events": [{"name": e.name, **dict(e.attributes or {})} for e in span.events or ()]}
        for span in sorted(exporter.get_finished_spans(), key=lambda s: s.start_time or 0)
        if span.name == "chat" or "gen_ai.tool.name" in (span.attributes or {})
    ]
    folder = Path(raw).expanduser()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = _exchanges_path(folder, case, ".json")
    path.write_text(json.dumps(calls, ensure_ascii=False, default=str), encoding="utf-8")
    path.chmod(0o600)

def _dump_judgement(judgement, case: str) -> None:
    """Keep every raw vote beside the private exchanges, including indecisive scores."""
    from nora.subject.eval_evidence import current

    if judgement is not None and (evidence := current()):
        evidence.record("judge_result", case=case, verdict=judgement.verdict,
                        samples=getattr(judgement, "samples", ()), error=judgement.error)
    raw = os.environ.get(EXCHANGES_ENV, "").strip()
    if not raw or judgement is None:
        return
    folder = Path(raw).expanduser()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = _exchanges_path(folder, case, "-judge.json")
    path.write_text(json.dumps({
        "criterion": getattr(judgement, "criterion", ""),
        "verdict": judgement.verdict,
        "samples": getattr(judgement, "samples", ()),
        "error": judgement.error,
    }, ensure_ascii=False), encoding="utf-8")
    path.chmod(0o600)


def _tool_inputs(exporter: InMemorySpanExporter) -> tuple[tuple[str, str], ...]:
    """`(tool, input)` per executed tool, in start order (see `NORA_TOOL_INPUTS`).
    An input Strands did not record is an empty string, which a grader must
    read as «not captured», never as «passed nothing»."""
    spans = [
        span for span in exporter.get_finished_spans()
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


_CLOCK_LINE = re.compile(
    r"Right now it is (?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday) "
    r"\d{1,2} [A-Z][a-z]+ \d{4}, \d{2}:\d{2}[^\n]*?\.(?=\s|\\n|$)"
)


def _shown_now(exporter: InMemorySpanExporter) -> str | None:
    """The clock line the turn's first model call carried, or None when no
    call was captured or none carried one (see `NORA_SHOWN_NOW`)."""
    chats = [
        span for span in exporter.get_finished_spans()
        if (span.attributes or {}).get("gen_ai.operation.name") == "chat"
    ]
    for span in sorted(chats, key=lambda s: s.start_time or 0):
        values = [*(span.attributes or {}).values()]
        for event in span.events or ():
            values.extend((event.attributes or {}).values())
        for raw in values:
            if isinstance(raw, str):
                found = _CLOCK_LINE.search(raw)
                if found:
                    return found.group(0)
    return None


#: `<transcript window="N" description="…">…rows…</transcript>`
#: (`nora.domain.blocks.ContextBlock.render`, `nora.agent.prefill.
#: _transcript_block`) — the body is what `_transcript_block` names group 1.
#: A body row is XML-escaped (R-13/R-13b), so a real `</transcript>`
#: cannot appear inside one and end the match early; `re.DOTALL` lets `.`
#: cross the row boundaries a multi-row window always has.
#:
#: Runs on the DECODED text (`_texts_in`), never on the raw span attribute — Strands writes
#: that as `json.dumps(..., ensure_ascii=False)` (`strands.telemetry.tracer.serialize`), so a
#: real body's newline is the two characters `\` `n` there, not the one this pattern's
#: `\n?`/`re.DOTALL` assume. Matching the raw JSON text would find `</transcript>` a line
#: early and leave a literal `\n` at each end of the captured group — the exact shape
#: `_shown_now`'s own clock-line pattern already hedges for with `(?=\s|\\n|$)`, which this
#: module's regexes are not otherwise immune to just because they look like plain text.
_GROUP_TRANSCRIPT = re.compile(
    r'<transcript\b[^>]*>\n?(.*?)\n?</transcript>', re.DOTALL,
)


def _strings_in(obj: Any) -> list[str]:
    """Every string leaf in a JSON-decoded value, depth first — a content
    block's `text`, a GenAI-latest message's `parts[].content`, or anything
    else a future Strands convention nests a string under. Not modelled by
    name on purpose: `_texts_in`'s docstring has the reason."""
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, dict):
        return [s for v in obj.values() for s in _strings_in(v)]
    if isinstance(obj, list):
        return [s for v in obj for s in _strings_in(v)]
    return []


def _texts_in(raw: str) -> list[str]:
    """The real, unescaped text a captured span attribute VALUE carries.

    Strands serialises a message's content (or, under the latest GenAI
    convention, a whole `input_messages` list) through `json.dumps(...,
    ensure_ascii=False)` before writing it onto the span
    (`strands.telemetry.tracer.serialize`/`_add_event_messages`) — so the
    attribute VALUE is a JSON STRING, and a body's newline, quote or CJK
    character is exactly what `json.loads` turns back into the one the model
    was actually sent. This decodes it and walks every string leaf
    (`_strings_in`) rather than modelling the legacy `[{"text": "…"}]` and
    latest `[{"role", "parts": [{"type": "text", "content": "…"}]}]` shapes
    by name, because the ONE property both share — the block's true text is
    a string somewhere in the decoded tree — is all a caller here needs, and
    modelling the shape is how a convention change breaks this silently.

    `raw` that is not JSON — `gen_ai.operation.name`'s own value, a `finish_
    reason`, or a plain-string test fixture — is
    returned as itself: the search this feeds already tolerates a value with
    nothing to find, and a caller that built a fixture with a bare Python
    string (real newlines, real quotes) still gets searched correctly.
    """
    try:
        decoded = json.loads(raw)
    except (json.JSONDecodeError, ValueError, RecursionError):
        return [raw]
    return _strings_in(decoded)


def _shown_transcript(
    exporter: InMemorySpanExporter, *, agent: str | None = None,
) -> str | None:
    """The `<transcript>` block's body exactly as the turn's own model
    call carried it — the window HER TURN rendered, quote-chase growth
    included, read back off the call rather than re-derived from
    `context_window` (`sandbox_from_snapshot`'s `Sandboxed.transcript` is every
    row up to the instant, unbounded, so a judge could be handed a line she was
    never shown).

    **`agent` scopes this to the TURN's own calls (`_under_agent`), and that
    is load-bearing, not a nicety.** The relevance gate renders its OWN
    `<transcript>` too (`nora.ingest.relevance_gate.RelevanceGate`,
    on a raw model call — see `_under_agent`'s docstring), and `[participation]`
    and `[relevance_gate]` are one subsystem (`ENTRY_POINTS["participation"]`'s
    own comment): a `participation` drive can carry the gate's admission call
    BEFORE the turn's own reply call, both as `chat`-operation spans. Scanning
    every captured span with no filter, earliest first, would hand the judge
    the GATE's window — read at a different bound, answering a different
    question — instead of the turn's. Caller passes the subject's own agent
    name (`subject.cfg.agent.name`, the same value `_model_calls(exporter,
    agent=...)` already scopes spend to); `None` scans unfiltered, which is
    only correct for an entry point with no gate ahead of it or a test fixture
    with no `invoke_agent` span at all.

    Same scan `_shown_now` runs for the clock line otherwise: every string on
    every captured `chat`-operation span (decoded through `_texts_in`),
    attributes then events, earliest span first. The block is
    assembled once per turn and rides on every model call the turn makes, so
    the first match, within the scoped spans, is the turn's own render.

    **Byte-identical to the block `ContextBlock.render()` produced**, proven
    (not merely claimed) by `tests/unit/test_tool_route_grader.py::
    test_shown_transcript_decodes_the_real_strands_serialized_span`, which
    round-trips a realistic multi-row window — multi-line body, a quote,
    CJK, an attacker row whose body is a literal `</transcript>` —
    through the real renderer, the real `strands.telemetry.tracer.serialize`,
    and this function, and asserts equality.

    `None` when no call was captured, or the scoped calls carried no such
    block — a room whose window rendered with an empty body and was dropped
    before it reached the model (`nora.domain.blocks.assemble` drops an empty
    block entirely), or the span capture itself breaking. `_drive` treats
    `None` here as an ERROR draw when the case was going to be judged
    (`_judge_source`'s call site) rather than a silent blind grade — see that
    call site's own comment for why `source=None` is not, on its own,
    fail-closed (DEC-75).
    """
    spans = exporter.get_finished_spans()
    if agent is not None:
        spans = _under_agent(spans, agent)
    chats = [
        span for span in spans
        if (span.attributes or {}).get("gen_ai.operation.name") == "chat"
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


#: A top-level context block as `ContextBlock.render()` writes it: an opening
#: tag named for a registered block type, the body on its own lines, the
#: matching close. Names come from `BLOCK_TYPES` (every block the prefill can
#: serve), longest first so `person` never wins over `person_account`. Bodies
#: are XML-escaped (R-13), so a member's text cannot close one early, and an
#: element nested inside a block's body starts AFTER that block's own opening
#: tag, so `finditer` consumes the outer block first and never yields the
#: nested one on its own.
_CONTEXT_BLOCK = re.compile(
    r"<(" + "|".join(sorted(map(re.escape, BLOCK_TYPES), key=len, reverse=True))
    + r")\b[^>]*(?<!/)>\n.*?\n</\1>",
    re.DOTALL,
)


def _shown_blocks(
    exporter: InMemorySpanExporter, *, agent: str | None = None,
) -> tuple[tuple[str, str], ...] | None:
    """`(block name, block as rendered)` for every context block in the message
    that carried the turn's `<transcript>` — `build_prefill`'s volatile
    message, the clock line plus `assemble(declared)` — read off the turn's own
    first model call exactly as `_shown_transcript` reads the window, and
    scoped by `agent` for the same reason (the relevance gate renders a
    `<transcript>` of its own).

    Anchored on the transcript block rather than on any message with a tag in
    it: the tag message (`<tag_message>`, `<replying_to>`) is the judge's
    `asked`, and the system prompt is the doctrine, which the judge gets on its
    own. `None` when no call carried the window — the caller checks the names
    against `_blocks_rendered` too, so a block the prefill built and this
    parse missed is an ERROR rather than a judge grading without it.
    """
    spans = exporter.get_finished_spans()
    if agent is not None:
        spans = _under_agent(spans, agent)
    chats = [
        span for span in spans
        if (span.attributes or {}).get("gen_ai.operation.name") == "chat"
    ]
    for span in sorted(chats, key=lambda s: s.start_time or 0):
        values = [*(span.attributes or {}).values()]
        for event in span.events or ():
            values.extend((event.attributes or {}).values())
        for raw in values:
            if not isinstance(raw, str):
                continue
            for text in _texts_in(raw):
                if _GROUP_TRANSCRIPT.search(text):
                    return tuple(
                        (found.group(1), found.group(0))
                        for found in _CONTEXT_BLOCK.finditer(text)
                    )
    return None


def _public_input(exporter: InMemorySpanExporter, rendered: str) -> str | None:
    """Read the public assembly back from the actual chat input, never expected_output."""
    for span in exporter.get_finished_spans():
        if (span.attributes or {}).get('gen_ai.operation.name') != 'chat':
            continue
        values = list((span.attributes or {}).values())
        for event in span.events or ():
            values.extend((event.attributes or {}).values())
        for raw in values:
            if isinstance(raw, str):
                for text in _texts_in(raw):
                    if text == rendered and '<social_post' in text:
                        return text
    return None


def _blocks_rendered(exporter: InMemorySpanExporter) -> tuple[str, ...] | None:
    """`nora.prefill.blocks_rendered` off the first `agent.prefill` span — the
    blocks `build_prefill` itself says it served with a body — or `None` when
    no such span was captured (`_blocks_empty` has why `None` is its own fact)."""
    for finished in exporter.get_finished_spans():
        if finished.name == "agent.prefill":
            raw = str((finished.attributes or {}).get("nora.prefill.blocks_rendered", ""))
            return tuple(name for name in raw.split(",") if name)
    return None


def _recall_blocks_problem(
    blocks: tuple[tuple[str, str], ...] | None, rendered: tuple[str, ...] | None,
) -> str | None:
    """Why a context-dependent draw cannot be judged on what she was shown, or
    `None` when it can. Fail closed: a judge that misses a block she read
    grades a grounded recall as fabricated, which is the defect this exists
    to end — so an uncaptured or incomplete set is an ERROR, never a blind
    grade."""
    if blocks is None:
        return ("no context blocks were captured off the turn's own model call; "
                "a context-dependent draw is not judged without them")
    if rendered is None:
        return ("no agent.prefill span was captured, so the blocks she was shown "
                "cannot be checked complete; a context-dependent draw is not judged")
    missing = sorted(set(rendered) - {name for name, _ in blocks})
    if missing:
        return (f"the prefill rendered {missing} but the turn's model call was not "
                "read back with them; a context-dependent draw is not judged without them")
    return None


_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def date_shown(clock_line: str) -> datetime | None:
    """The date a clock line states, or None if it states none."""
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
    """Whether `text` writes `day` out absolutely, in any of the usual forms:
    «26 September», «September 26», «Sep 26», an ISO date, 9月26日, 26/9."""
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


@dataclass(frozen=True)
class Spec:
    """What the spine needs that the SDK's `Case` does not carry."""

    #: The deployment's CLONE — `nora_eval` on the deploy host — read and
    #: never written. Every case composes against a sandbox database of its
    #: own cloned beside it (`nora.subject.sandbox_database`), and the
    #: moment it names is read out of this one. NOT the deployment's live
    #: database: `python -m evals` refuses a name that is not a clone's.
    source_url: str
    entry: str = "participation"
    overrides: dict[str, Any] | None = None
    #: Case name -> the services plan that opens the case's isolated world:
    #: `RecordedServices` for anchored draws, or a request-aware plan for the
    #: live-clock entry — the contract is `open(database_url, redis=True)`.
    services: Mapping[str, Any] | None = None
    #: The measurement's judge settings, bound to isolated routes per case.
    judge: Any = None
    #: The roster and the room set every subject composes with — the
    #: DEPLOYMENT'S OWN `identity.toml` and `policy.toml`, verbatim, read
    #: from `$NORA_DEPLOYMENT_DIR` when `None`. A test that reconstructs a
    #: room of its own states its own pair; an eval run never does.
    identity: str | None = None
    policy: str | None = None
    #: An already-migrated blank database beside the source to clone each
    #: sandbox from (`sandbox_database`'s own). `None` builds one per source.
    template: str | None = None
    #: Deployment facts for presence criteria; None reads the deployment directory.
    deployment_config: str | None = None
    #: Full SQL restoration or snapshot seeding, retaining the same functional config.
    full_restore: bool = False
    #: The measurement claim bound before dispatch — stamped on every draw.
    measurement: Measurement = PROTOCOL


#: Where the deployment's policy and roster live. Copied verbatim into each
#: case's own temp workdir, NEVER into the repo — `policy.toml` and
#: `identity.toml` are gitignored precisely because they are the PII (real
#: names, phone numbers, real room ids), and that does not change because an
#: eval wants them.
#:
#: Read from the deployment rather than authored: an authored roster drifts
#: from the real one, and faking the NAMES while the bodies keep them is worse
#: than either — message bodies name roster members outright, so a faked
#: roster makes the room talk about people who are not in it.
_DEPLOYMENT_DIR = Path(
    os.environ.get("NORA_DEPLOYMENT_DIR")
    or str(Path.home() / "workspace" / "nora")
)


def _deployment_policy() -> str:
    return _read_deployment("policy.toml")


def _deployment_identity() -> str:
    return _read_deployment("identity.toml")


def _deployment_config() -> str:
    return _read_deployment("config.toml")






def _presence_facts(
    spec: Spec, md: Mapping[str, Any], *, room: tuple[str, str],
    shown: str | None, tools: tuple[str, ...],
) -> str | None:
    """The judge's ground truth for a `presence` case, or `None` for every
    other case. Built from the DEPLOYMENT's files and the case, never from the
    subject — so it is the same facts whichever arm ran."""
    if "presence" not in tuple(md.get("criteria") or ()):
        return None
    config = tomllib.loads(
        spec.deployment_config if spec.deployment_config is not None
        else _deployment_config()
    )
    return facts(
        policy_toml=spec.policy if spec.policy is not None else _deployment_policy(),
        room=room,
        handles=deployment_handles(config),
        states=held_states(deployment_networks(config), varied_transport(md)),
        shown=shown,
        tools=tools,
    )


def _read_deployment(name: str) -> str:
    """Fail-closed: a case without the deployment's own files would silently
    fall back to an invented room and a one-person roster, which is the
    divergence this whole layer exists to close."""
    path = _DEPLOYMENT_DIR / name
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise RuntimeError(
            f"a case needs the deployment's {name} and {path} is unreadable "
            f"({exc}). It reconstructs a REAL room, so it needs that room's "
            "own policy entry and the roster its speakers resolve through. "
            "Run this where the deployment lives, or point "
            "$NORA_DEPLOYMENT_DIR at it "
            "(docs/engineering/evaluation-subject.md)."
        ) from exc


def substitute_trigger(text: str, trigger: str) -> str:
    """Render `{trigger}` / `{trigger_split}` against the CONFIGURED trigger.

    Dropping it would break cases silently: `near_miss.yaml`'s cases assert that
    trigger-SHAPED text does not fire, and a literal `{trigger}` does not fire
    either — so they would PASS while asserting nothing.

    The corpus holds RULES about `nora.tag.is_tagged`'s boundaries, not
    literals. Rendered at DRIVE time against the composed subject's own
    `engagement.trigger.text`, which is the deployment's — a corpus cannot
    state a trigger of its own.

    `{trigger_split}` is the same trigger with a space after its first
    character — how "broken by whitespace" is expressed for an arbitrary
    trigger.
    """
    split = f"{trigger[:1]} {trigger[1:]}" if len(trigger) > 1 else trigger
    return text.replace("{trigger_split}", split).replace("{trigger}", trigger)


#: A staged candidate whose body reached the notebook (`nora.domain.notes.
#: CANDIDATE_CREATED`: a new note or a revision appended to one).
_WRITTEN = "created"




















@contextlib.asynccontextmanager
async def _sandbox_for(spec: Spec, now: datetime) -> AsyncIterator[str]:
    """The case's own database: empty and migrated (`sandbox_database`, the
    snapshot path seeds it after `obtain()`), or already holding every
    restorable store as of `now` (`sandbox_as_of`, `Spec.full_restore`).
    Both are cloned from the same blank template and dropped on exit."""
    if spec.full_restore:
        async with sandbox_as_of(spec.source_url, now, template=spec.template) as (url, _):
            yield url
    else:
        async with sandbox_database(spec.source_url, template=spec.template) as url:
            yield url


def _measured_result(result: dict[str, Any], measurement: Measurement) -> dict[str, Any]:
    """Stamp the bound measurement's claim onto the draw's native state."""
    states = {e.name: e.state for e in result.get("environment_state", [])}
    stamped = [EnvironmentState(name=NORA_MODE, state=measurement.mode),
               EnvironmentState(name=NORA_BEHAVIOR, state=measurement.per_draw(
                   error=states.get(NORA_ERROR),
                   judged=states.get(NORA_JOURNEY) or states.get(NORA_JUDGED)))]
    return {**result, "environment_state": [*result.get("environment_state", []), *stamped]}


def retain_report(evidence: Any, corpus: str, report: Any, *, experiment: Any = None,
                  coverage: dict[str, Any] | None = None,
                  measurement: Measurement = PROTOCOL) -> dict[str, Any]:
    """Retain the SDK's own report beside its expected-row accounting and
    the three result axes — the same rows every consumer reads."""
    from evals.accounting import evidence_outcome, reconcile_report, report_outcome

    if coverage is None:
        coverage = reconcile_report(experiment, report) if experiment is not None else {
            "status": "UNKNOWN", "expected": None, "observed": None,
            "errors": ["expected manifest unavailable"]}
    ev = evidence_outcome(evidence)
    outcome = report_outcome(report, coverage, experiment=experiment,
                             evidence=ev, measurement=measurement)
    payload = {"corpus": corpus, "report": report.model_dump(mode="json"),
               "mode": measurement.mode, "coverage": coverage,
               "behavior": outcome["behavior"]["status"], "outcome": outcome}
    retained = {**payload, "evidence": {
        **ev["receipt"], "scope": "validated prefix; run terminal pending"}}
    evidence.retain(f"corpus-{corpus}.json", json.dumps(retained, ensure_ascii=False).encode())
    return payload


async def _drive(case: Case, spec: Spec) -> dict[str, Any]:
    from nora.subject.eval_evidence import current

    if (evidence := current()) is None:
        return _measured_result(await _drive_uncaptured(case, spec), spec.measurement)
    spec.measurement.bind(evidence)
    with evidence.case(
            case.name or "unnamed", input=case.input,
            metadata={"case": case.model_dump(mode="json"), "entry": spec.entry}):
        try:
            result = _measured_result(await _drive_uncaptured(case, spec), spec.measurement)
        except Exception as exc:
            from evals.results import task_error

            if evidence.failure is None:
                evidence.result(_measured_result(
                    task_error(exc, spec.source_url), spec.measurement))
            raise
        evidence.result(result)
        return result


async def _drive_uncaptured(case: Case, spec: Spec) -> dict[str, Any]:
    """One isolated protocol draw, retaining the production subject assembly."""
    spec = dataclasses.replace(spec, entry=(case.metadata or {}).get("entry", spec.entry))
    recording = recording_for(case, spec.services, spec.measurement)
    from nora.subject.eval_evidence import current

    if current() is None:
        raise EvidenceError("canonical_capture_unavailable")
    return await _drive_draw(case, spec, recording=recording)


async def _drive_draw(case: Case, spec: Spec, *, recording: RecordedServices) -> dict[str, Any]:
    """Drive the deployment subject at its real anchor; unanchored cases are errors."""
    from evals.rebuilt.domain import Moment
    from evals.rebuilt.entry import ENTRY_POINTS

    port = ENTRY_POINTS[spec.entry]
    md = case.metadata or {}
    if port.live_clock:
        return await _drive_journey(case, spec, recording=recording)
    shot = dict(md.get("snapshot") or {})
    if not shot:
        raise ValueError(
            f"case {case.name!r} is UNANCHORED: it names no `snapshot:` "
            "(a real room and a real instant) and is not parked. A case with "
            "no anchor cannot run — there is no room to reconstruct — and is "
            "an ERROR rather than a skip, so the report shows the work "
            "(docs/engineering/evaluation-subject.md)."
        )
    unknown = set(shot) - SNAPSHOT_KEYS
    if unknown:
        raise ValueError(
            f"case {case.name!r}'s `snapshot:` states {sorted(unknown)}; "
            f"only {sorted(SNAPSHOT_KEYS)} are a case's to state — the "
            "culture key and unit are the deployment's policy entry's, and "
            "a window or limit is production's config's (R7)"
        )
    identity = spec.identity if spec.identity is not None else _deployment_identity()
    policy = spec.policy if spec.policy is not None else _deployment_policy()
    spec = dataclasses.replace(spec, identity=identity, policy=policy)
    room = (str(shot["platform"]), str(shot["conversation_id"]))
    before_ms = int(shot["before_ms"])
    clock_ms = before_ms
    now = datetime.fromtimestamp(clock_ms / 1000, tz=UTC)
    workdir = Path(tempfile.mkdtemp(prefix="nora-case-"))
    subject = None
    from nora.subject.circle import CircleOverlay, seed_job
    overlay = CircleOverlay(**md['circle_overlay']) if md.get('circle_overlay') else None
    try:
        async with (_sandbox_for(spec, now) as database_url,
                    recording.open(database_url, redis=True) as environment,
                    contextlib.AsyncExitStack() as owned):
            drawn_subject = SubjectSpec(
                database_url=database_url, workdir=workdir, room=room,
                environment=environment, overrides=spec.overrides, identity=identity, policy=policy,
                now=now,
            )
            subject = await obtain(drawn_subject)
            names = surface_tool_names(subject)
            if not {"memory_search", "memory_read"} <= names:
                raise ValueError("the canonical subject did not compose its memory read tools")
            if spec.judge is not None:
                spec = dataclasses.replace(spec, judge=spec.judge.bind(subject.cfg))
            from nora.subject.eval_evidence import current, fingerprint

            if evidence := current():
                evidence.record("subject_ready", files={
                    name: await asyncio.to_thread(fingerprint, workdir / name)
                    for name in ("config.toml", "identity.toml", "policy.toml")
                }, computer_enabled=subject.cfg.computer.enabled,
                    browse_enabled=subject.cfg.computer.browse.enabled,
                    defer_tools=subject.cfg.llm.defer_tools)
            # A turn needs its actual platform adapter in the declared subject.
            if port.drives_a_turn:
                platform = room[0]
                enabled = getattr(
                    getattr(subject.cfg.platforms, platform, None), "enabled", False,
                )
                if not enabled:
                    raise ValueError(
                        f"case {case.name!r} drives a turn (entry={spec.entry!r}) "
                        f"in a {platform} room, but the declared subject composes no "
                        f"{platform} adapter"
                    )
            transport = None
            if spec.full_restore:
                # Already seeded, every store, before `obtain()`: this reads
                # back what the drive needs and VERIFIES the row map is the
                # identity (`restored_room`'s own docstring).
                seeded = await restored_room(
                    subject, source_url=spec.source_url, before_ms=before_ms,
                )
            else:
                seeded = await sandbox_from_snapshot(
                    subject,
                    source_url=spec.source_url,
                    before_ms=before_ms,
                    leave_room_for_arrival=port.delivers_input,
                )
            # A case about a document she already made
            # has to make it, the production source holding none. Refused on a
            # subject with `[documents]` off, never read as a model failure.
            await seed_documents(subject, case.name, md.get("documents") or ())
            # LAST, after every seed: the sandbox's Cognitive Graph search
            # index, rebuilt by production's projection and holding the
            # source's vectors where the indexed text is identical, or refused
            # (`nora.subject.sandbox_index`). One line per sandbox.
            # Built once per key and applied to the next draw seeded alike
            # (`IndexCache`): the key declares what decided the rows, and
            # `index_sandbox` adds the digest of the searchable rows seeding projects.
            built = await index_sandbox(
                subject.database_url, source_url=spec.source_url,
                model_id=subject.cfg.memory.index.embedder_model,
                cache=_INDEX_CACHE,
                key=(
                    spec.full_restore, room, before_ms, port.delivers_input,
                    json.dumps(md.get("documents") or [], sort_keys=True),
                ),
            )
            print(f"  {case.name}: {built.line()}", flush=True)
            exporter = _prefill_capture()
            exporter.clear()
            nora_case = _as_nora_case(case, spec, trigger=subject.cfg.engagement.trigger.text)
            # The moment, RESOLVED: where it was read from and how the
            # sandbox renumbered it — for an entry point whose input is a
            # record of the moment rather than the room it happened in.
            nora_case = dataclasses.replace(
                nora_case, moment=Moment(source_url=spec.source_url, rows=seeded.rows),
            )
            job = None
            if overlay and overlay.job:
                job_id = await seed_job(subject, overlay, person=nora_case.person, now_ms=clock_ms)
                # Reuse the overlay's SQL store; retain the exact seeded row, not a label.
                from uuid import UUID

                from nora.subject.circle import SqlComputeJobStore, create_sql_engine

                job_engine = create_sql_engine(subject.database_url)
                try:
                    job = await SqlComputeJobStore(job_engine).get(UUID(job_id))
                finally:
                    await job_engine.dispose()

            capture = await owned.enter_async_context(subject_effects(subject))
            outcome = await capture.drive(port, nora_case, now_ms=clock_ms)
            if spec.judge is not None and outcome.error is None:
                spec = dataclasses.replace(spec, judge=spec.judge.bind_evidence(capture.latest))
            blocks_empty = _blocks_empty(exporter)
            # BEFORE the judge: these describe what the SUBJECT spent, and a
            # judge's draws are the eval layer's own cost.
            spend = _model_calls(exporter)
            # A subject that names no agent (a test fake) reports no turn
            # subset rather than a guessed one.
            agent_name = getattr(getattr(subject.cfg, "agent", None), "name", None)
            if agent_name:
                turn = _model_calls(exporter, agent=agent_name)
                spend.update({f"turn.{k}": v for k, v in turn.items()})
            tools_called = _tools_called(exporter)
            tool_results = _tool_results(exporter)
            tool_inputs = _tool_inputs(exporter)
            outcome = dataclasses.replace(
                outcome, reactions=_reaction_receipts(tool_results, tool_inputs),
            )
            _dump_exchanges(exporter, case.name)
            shown_now = _shown_now(exporter)
            # `agent=agent_name`: the turn's own render, never the relevance
            # gate's (`_shown_transcript`'s own docstring).
            shown_transcript = _shown_transcript(exporter, agent=agent_name or None)
            shown_blocks = _shown_blocks(exporter, agent=agent_name or None)
            if port.public_audience:
                shown_transcript = _public_input(exporter, outcome.shown)
                if shown_transcript is None:
                    outcome = dataclasses.replace(
                        outcome, error='public model input capture missing')
            blocks_rendered = _blocks_rendered(exporter)
            shown = shown_where(exporter.get_finished_spans())
            _SPEND.append(spend)
            measured_overlay = (dataclasses.replace(overlay, memory=None)
                                if port.public_audience and overlay else overlay)
            problem = _circle_execution_problem(
                measured_overlay, tool_results, shown_blocks, tools_called,
                job=job, room=subject.room)
            if problem and outcome.error is None:
                outcome = dataclasses.replace(outcome, error=problem)
            if (overlay or port.public_audience) and outcome.responded and spec.judge is None:
                outcome = dataclasses.replace(
                    outcome, error='controlled reply requires semantic judge')
            environment.check()
            judged_why = ""
            judgement = None
            # Judged HERE, while the
            # subject is alive, because the judge needs the doctrine she
            # actually ran ON, not a copy read off disk.
            if spec.judge is not None and outcome.responded and outcome.error is None:
                if shown_transcript is None:
                    # NOT fail-closed to fall through to `source=None`: `Judge.
                    # grade` still answers with no source ("meaningful with or
                    # without source data") — it grades BLIND, which its own
                    # call comment already names (DEC-75) and which the judge
                    # cannot itself tell apart from a case that carries no
                    # source BY DESIGN (an injection case, say). A turn that
                    # SPOKE always ran `build_prefill`, which renders
                    # `<transcript>` unconditionally, so a miss here,
                    # scoped to this turn's own agent, is the CAPTURE breaking
                    # — an ERROR about the instrument, never a verdict about
                    # her, and it must cost a judged draw rather than spend one
                    # on nothing.
                    outcome = dataclasses.replace(
                        outcome,
                        error=(
                            "no <transcript> was captured off the turn's "
                            "own model call; the judge's source cannot be bound "
                            "to the window she was shown, so this draw is not "
                            "judged (#459)"
                        ),
                    )
                elif _CONTEXTUAL_CRITERIA.intersection(md.get("criteria") or ()) and (
                    blocks_problem := (None if port.public_audience else
                        _recall_blocks_problem(shown_blocks, blocks_rendered))
                ):
                    outcome = dataclasses.replace(outcome, error=blocks_problem)
                elif shown_now is None and not port.public_audience:
                    outcome = dataclasses.replace(
                        outcome, error="no clock line was captured off the model call; "
                        "the judge cannot check time claims against what she was shown",
                    )
                else:
                    from evals.rebuilt.grading import criteria_for

                    criteria = tuple(md.get("criteria") or ())
                    judge_facts = _presence_facts(
                        spec, md, room=room, shown=shown, tools=tools_called,
                    )
                    if judge_facts is None:
                        # Read while the sandbox still exists: the records
                        # the case names, as they stood at the instant.
                        judge_facts = await recall_facts(
                            subject, md, now_ms=seeded.now_ms,
                        )
                    extra = criteria_for(criteria, acceptance=str(case.expected_output or ""))
                    judgement = await spec.judge.grade(
                        said=outcome.response,
                        asked=nora_case.input,
                        doctrine=(subject.deps.doctrine_store.get(applies_to='summons').doctrine_text
                                  if port.public_audience else subject.deps.doctrine.doctrine_text),
                        # The SOURCE the reply had to ground against — the
                        # window her turn actually RENDERED (`shown_transcript`),
                        # not `seeded.transcript` (every row
                        # `sandbox_from_snapshot` read back, unbounded — the
                        # room up to the instant, not what she was shown), and
                        # for a reporting case the tool results too.
                        # `recall_grounded` reads every other block she
                        # was shown too (`_judge_source`'s docstring).
                        source=_judge_source(
                            shown_transcript, tool_results, criteria, shown_blocks or (),
                            clock=shown_now,
                        ),
                        extra=extra,
                        facts=judge_facts,
                    )
                    outcome = dataclasses.replace(
                        outcome, judged=judgement.verdict, error=judgement.error,
                    )
                    judged_why = str(getattr(judgement, "why", "") or "")

            environment.check()
            _dump_judgement(judgement, case.name)
            outcome = outcome_with_budget_error(outcome, spec.measurement)
            await _close(subject)
            subject = None
            return {
                "output": outcome.response,
                "environment_state": [
                    EnvironmentState(name=NORA_ERROR, state=outcome.error),
                    EnvironmentState(name=NORA_EFFECTS, state=capture.receipt()),
                    EnvironmentState(name=NORA_TOKEN, state=outcome.outcome_token),
                    EnvironmentState(name=NORA_SAID, state=len(outcome.said)),
                    EnvironmentState(name=NORA_REACTIONS, state=outcome.reactions),
                    EnvironmentState(name=NORA_DELIVERY, state=outcome.delivery),
                    EnvironmentState(name=NORA_ADMITTED, state=outcome.admitted),
                    EnvironmentState(name=NORA_BLOCKS_EMPTY, state=blocks_empty),
                    *(EnvironmentState(name=k, state=v) for k, v in spend.items()),
                    EnvironmentState(name=NORA_TOOLS, state=tools_called),
                    EnvironmentState(name=NORA_TOOL_RESULTS, state=tool_results),
                    EnvironmentState(name=NORA_TOOL_INPUTS, state=tool_inputs),
                    EnvironmentState(name=NORA_SHOWN_NOW, state=shown_now),
                    EnvironmentState(name=NORA_JUDGED_WHY, state=judged_why),
                    EnvironmentState(name=NORA_SHOWN_WHERE, state=shown),
                    EnvironmentState(name=NORA_TRANSPORT, state=transport),
                ],
            }
    except RoomNotInPolicyError as exc:
        # A pseudonymised anchor with no map in effect is refused, and the
        # message says what would resolve it.
        if pseudonyms.active():
            # With a map in effect the room in the message is a REAL id: the
            # log is read and quoted, so the room is withheld here.
            raise RoomNotInPolicyError(
                "the case's room is not in the deployment's policy even through the "
                "pseudonym map (room withheld); add its pseudonym to the host map"
            ) from None
        raise RoomNotInPolicyError(f"{exc}; {pseudonyms.HINT}") from exc
    finally:
        # Hundreds of cases at several samples is as many connection pools. `EvalTaskHandler`'s
        # own hooks are SYNC and `_close()` is not, so teardown cannot live
        # there and lives here.
        if subject is not None:
            await _close(subject)
        shutil.rmtree(workdir, ignore_errors=True)


async def _drive_journey(case: Case, spec: Spec, *, recording: Any) -> dict[str, Any]:
    """The live-clock path: the case's services plan opens its world, the
    case's own `SubjectSpec` composes the deployment subject against it,
    and the drive runs the `App`'s own loop — `journey_initial_state`
    restores a declared `snapshot:`'s store before the world opens."""
    from evals.rebuilt.entry import ENTRY_POINTS
    from nora.subject.eval_evidence import read_events

    port = ENTRY_POINTS[spec.entry]
    now = datetime.now(tz=UTC)
    workdir = Path(tempfile.mkdtemp(prefix="nora-journey-"))
    subject = None
    try:
        async with (journey_initial_state(
                        (case.metadata or {}).get("snapshot"),
                        case_name=case.name or "unnamed",
                        source_url=spec.source_url, template=spec.template,
                        full_restore=spec.full_restore, now=now) as initial,
                    recording.open(initial.database_url, redis=True) as environment):
            plan = getattr(environment, "world", None)
            if plan is None or getattr(plan, "subject_spec", None) is None:
                raise EvidenceError(
                    f"services for case {case.name or 'unnamed'!r} are not a "
                    "generated journey world: the live-clock entry requires "
                    "a request-aware services plan carrying `subject_spec`"
                )
            subject = await obtain(plan.subject_spec(
                initial.database_url, environment, workdir=workdir))
            await initial.verify(subject)
            from nora.subject.eval_evidence import current, fingerprint

            if evidence := current():
                evidence.record("subject_ready", files={
                    name: await asyncio.to_thread(fingerprint, workdir / name)
                    for name in ("config.toml", "identity.toml", "policy.toml")
                }, computer_enabled=subject.cfg.computer.enabled,
                    browse_enabled=subject.cfg.computer.browse.enabled,
                    defer_tools=subject.cfg.llm.defer_tools)
            outcome = await port.drive(
                subject,
                _as_nora_case(case, spec,
                              trigger=subject.cfg.engagement.trigger.text),
                now_ms=int(now.timestamp() * 1000),
            )
            environment.check()
            report_ref = None
            if evidence is not None:
                for event in reversed(read_events(evidence.path)):
                    if event.get("kind") == "journey_report":
                        report_ref = event.get("ref")
                        break
            return {
                "output": outcome.response,
                "environment_state": [
                    EnvironmentState(name=NORA_ERROR, state=outcome.error),
                    EnvironmentState(name=NORA_TOKEN, state=outcome.outcome_token),
                    EnvironmentState(name=NORA_SAID, state=len(outcome.said)),
                    EnvironmentState(name=NORA_ADMITTED, state=outcome.admitted),
                    EnvironmentState(name=NORA_JUDGED, state=outcome.judged),
                    EnvironmentState(name=NORA_JOURNEY,
                                     state=outcome.judged or None),
                    EnvironmentState(name=NORA_JOURNEY_REPORT, state=report_ref),
                ],
            }
    except RoomNotInPolicyError as exc:
        if pseudonyms.active():
            raise RoomNotInPolicyError(
                "the case's room is not in the journey policy even through the "
                "pseudonym map (room withheld)"
            ) from exc
        raise
    finally:
        if subject is not None:
            await _close(subject)
        shutil.rmtree(workdir, ignore_errors=True)


def _as_nora_case(case: Case, spec: Spec, *, trigger: str) -> Any:
    from evals.rebuilt.domain import Case as NoraCase

    md = case.metadata or {}
    return NoraCase(
        name=case.name or "unnamed",
        entry=spec.entry,                         # type: ignore[arg-type]
        expect=md.get("expect", "either"),
        input=substitute_trigger(str(case.input), trigger),
        snapshot=dict(md.get("snapshot") or {}),
        person=str(md.get("person") or pseudonyms.resolve("miles_novak")),
        mention=bool(md.get("mention", False)),
        # Dreamer cases name the adaptor in their category.
        category=str(md.get("category") or ""),
        # `NoraCase.metadata`'s own docstring is "whatever else the corpus
        # recorded, carried verbatim" — `proactive_act` reads its `row` off
        # it and the note-candidates checks read `must_cite`/`anchor_date`.
        metadata=md,
    )


def nora_task(spec: Spec):
    """A `Callable[[Case], dict]` for `Experiment.run_evaluations_async`.

    **Sync on purpose.** `@eval_task`'s wrapper does not await, and every entry
    point is `async def`, so an un-wrapped coroutine would be graded as the
    string `'<coroutine object ...>'` and scored. Two escapes exist: pass a
    bare `async def` (which the SDK does await) and lose `TracedHandler` with
    it, or `asyncio.run` inside a sync function. This takes the second, because
    `TracedHandler` is the only thing that produces a `Session`, and a
    `Session` is what the level-bearing evaluators read.

    The cost is stated rather than hidden: this forces `max_workers=1`. That is
    not a concession — `TracedHandler` shares one span exporter and is
    documented as serial-only, so the constraint arrives twice and the second
    one is not ours to relax.
    """

    def task(case: Case) -> dict[str, Any]:
        async def bounded() -> dict[str, Any]:
            async with asyncio.timeout(_DRIVE_BUDGET):
                return await _drive(case, spec)

        try:
            return asyncio.run(bounded())
        except Exception as exc:                      # noqa: BLE001 — see module docstring
            from evals.results import task_error

            return _measured_result(task_error(exc, spec.source_url), spec.measurement)

    return task












class JourneyGrader(Evaluator):
    """The retained canonical verdict, including unresolved REVIEW judgments.

    A task error or missing/unknown verdict is ERROR. Protocol completion
    remains UNMEASURED as a production-behavior claim.
    """

    def evaluate(self, data: EvaluationData) -> list[EvaluationOutput]:
        error = state_of(data, NORA_ERROR)
        if error:
            return [EvaluationOutput(
                score=0.0, test_pass=False, reason=f"the case did not run: {error}",
                label=ERROR,
            )]
        status = state_of(data, NORA_JOURNEY)
        if not status:
            return [EvaluationOutput(
                score=0.0, test_pass=False,
                reason="no retained journey verdict was carried back",
                label=ERROR,
            )]
        report = state_of(data, NORA_JOURNEY_REPORT)
        return [EvaluationOutput(
            score=1.0 if status == PASS else 0.0,
            test_pass=status == PASS,
            reason=f"retained journey verdict {status}"
                   + (f" ({report})" if report else ""),
            label=status if status in (PASS, FAIL, REVIEW, ERROR) else ERROR,
        )]

    async def evaluate_async(self, data: EvaluationData) -> list[EvaluationOutput]:
        return self.evaluate(data)


class MeetsGrader(Evaluator):
    """The corpus port — delegates to
    `evals.rebuilt.domain.Outcome.meets()` rather than reimplementing its
    eleven-vocabulary logic (`go`/`no_go`/`speak`/`silence`/`reply`/
    `no_reply`/`create`/`update`/`none`/`either`/`remind`) a second time.

    `AbsenceGrader` covers a SUBSET of this (silence/speak/go/no_go) for the
    hand-written cases. `MeetsGrader` is for the PORTED corpora, several of
    which need `create`/`update`/`remind`/`either`/a judge's verdict, which
    `AbsenceGrader` was never built to read.

    Reconstructs a real `Outcome` from `environment_state` rather than
    re-deriving `.meets()`'s branches, so a future change to that method's
    logic (or its own eleven-case test suite) covers this grader for free.
    """

    def evaluate(self, data: EvaluationData) -> list[EvaluationOutput]:
        from evals.rebuilt.domain import Outcome

        error = state_of(data, NORA_ERROR)
        expect = (data.metadata or {}).get("expect", "either")
        # `.meets()` only ever reads `bool(self.said)` — never an element's
        # content or the exact count (that is `NORA_SAID`'s own job) — so a
        # single placeholder row stands in for "she said something."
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
                f"the case did not run: {error}" if error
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
            score=score, test_pass=(verdict == PASS), reason=reason, label=verdict,
        )


