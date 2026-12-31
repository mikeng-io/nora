"""Pure folding of stored pass items into a per-pass deed aggregate."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from nora.memory.domain.admission_proposals import CreateClaim, ProposalFields, RowFacts
from nora.memory.domain.delivery_arbitration import STOPPED

DeedOutcome = Literal["answered", "silent", "failed", "cut_off"]

_CUT_OFF_REASONS = frozenset({
    "limit_turns", "limit_total_tokens", "limit_output_tokens", "max_tokens", "cut_off", "bound",
})
_VETO_SILENCE_REASONS = frozenset({
    "cap_spent", "empty_reply", "doctrine_leak", "egress_block", "held",
    "refused", "unavailable", "no_send_call",
})
_URGENT_SILENCE_REASONS = frozenset({
    "cap_spent", "empty_reply", "doctrine_leak", "egress_block", "held",
})
_URGENT_FAILURE_REASONS = frozenset({"timeout", "veto", "refused_commit"})
_FAILED_TOOL_STATUSES = frozenset({"error", "failed", "refused", "unavailable", "cancelled"})
#: Every other status came from outside code, so the text says only that it was something else.
_KNOWN_TOOL_STATUSES = _FAILED_TOOL_STATUSES | frozenset({
    "ok", "success", "partial", "nothing_found", "not_found", "ambiguous", "held_for_review",
    "bad_arguments", "denied", "expired", "conflict", "started", "queued", "running", "pending",
})
_DOCUMENT_WRITES = frozenset({"document_publish", "document_revise", "document_set_status"})
_KNOWN_END_REASONS = (
    _CUT_OFF_REASONS
    | _VETO_SILENCE_REASONS
    | frozenset({
        "timeout", "veto", "refused_commit", "llm_error", "handler_error",
        "error", "cancelled", "unsettled_at_cutover", "no_destination",
        STOPPED,
    })
)


@dataclass(frozen=True, slots=True)
class DeedItem:
    """One stored pass item (`nora_pass_output`, `nora_act`, or `nora_act_outcome`)."""

    id: str
    kind: str
    at: datetime
    room: str | None
    occasion: str | None
    content: object
    identities: tuple[str, ...] = ()
    authority_intention: str | None = None
    exposure: str = "internal"
    lineage: object = None
    outcome_seq: int = 0


@dataclass(frozen=True, slots=True)
class FoldedDeed:
    """Deterministic aggregate folded from a pass's stored items."""

    pass_id: str
    room_key: str
    origin_room: str | None
    occasion: str
    revision: int
    text: str
    outcome: DeedOutcome
    incomplete: bool
    needs_answer: bool
    urgent: bool
    started_by: str | None
    intention_id: str | None
    handoff_note_id: str | None
    items: tuple[str, ...]
    stimulus_items: tuple[str, ...]
    identities: tuple[str, ...]
    occurred_at: datetime
    asserted_at: datetime


def parse_tool_call(content: object) -> dict[str, Any] | None:
    if not isinstance(content, list) or not content or not isinstance(content[0], str):
        return None
    try:
        parsed = json.loads(content[0])
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _is_plain_local_reply(call: dict[str, Any]) -> bool:
    arguments = call.get("arguments")
    args = arguments if isinstance(arguments, dict) else {}
    return (
        call.get("tool") == "message_send"
        and call.get("status") in ("ok", "success")
        and not args.get("room")
        and not args.get("heads_up")
    )


def _is_heads_up(call: dict[str, Any]) -> bool:
    arguments = call.get("arguments")
    args = arguments if isinstance(arguments, dict) else {}
    return call.get("tool") == "message_send" and bool(args.get("heads_up"))


def _act_outcome_label(act_kind: str, verdict: str, result: object) -> str:
    if act_kind == "delegation":
        if verdict == "uncertain":
            return "started"
        if verdict == "failed" and isinstance(result, dict) and result.get("reason") == "cancelled":
            return "cancelled"
    return verdict


def _act_label(act_kind: str, executor: str) -> str:
    if act_kind == "delegation":
        return "delegated job"
    return executor.replace(".", " ") or act_kind


def is_self_act_record(row: RowFacts) -> bool:
    """Whether `row` is a deed, handoff note, or deed answer (grounds only Nora's own acts)."""
    return row.table == "graph_deed" or (
        row.table == "nora_pass_output"
        and row.output_kind in ("handoff_note", "deed_answer")
    )


def self_act_citation_refusal(
    data: ProposalFields, evidence: tuple[RowFacts, ...], base: RowFacts | None,
    rows: Mapping[str, RowFacts],
) -> str | None:
    """Return the offending citation id if `evidence` cites a self-act row outside Nora's acts."""
    self_act = next((row for row in evidence if is_self_act_record(row)), None)
    if self_act is None:
        return None
    if not isinstance(data, CreateClaim) or data.part == "grade":
        return self_act.id
    about_targets = tuple(
        link.target for link in data.links
        if link.type == "about" and link.source == data.id
    )
    if about_targets:
        targets = [rows.get(ref) for ref in about_targets]
        nora_only = all(
            target is not None
            and target.pointer_kind == "nora"
            and target.pointer_ref == "nora"
            for target in targets
        )
    elif base is not None and not data.replace_about:
        nora_only = base.about_nora_only
    else:
        nora_only = False
    has_other = any(person is not None and person != "nora" for person in data.scope.identities)
    return None if (nora_only and not has_other) else self_act.id


@dataclass(slots=True)
class _CollectedItems:
    acts: dict[str, dict[str, Any]]
    latest_outcomes: dict[str, tuple[str, object]]
    tool_calls: list[dict[str, Any]]
    failures: list[str]
    silences: list[dict[str, Any] | None]
    handoff_note_id: str | None
    started_by: str | None
    intention_id: str | None
    incomplete: bool
    has_expression: bool
    #: Whether a line of hers in a live call was heard.
    spoke: bool = False


def _collect_items(items: tuple[DeedItem, ...]) -> _CollectedItems:
    acts: dict[str, dict[str, Any]] = {}
    outcome_rows: dict[str, list[tuple[int, datetime, str, object]]] = {}
    tool_calls: list[dict[str, Any]] = []
    failures: list[str] = []
    silences: list[dict[str, Any] | None] = []
    handoff_note_id: str | None = None
    note_ordinal = 0
    started_by: str | None = None
    intention_id: str | None = None
    incomplete = False
    has_expression = False
    spoke = False

    for item in items:
        if intention_id is None and item.authority_intention is not None:
            intention_id = item.authority_intention
        if item.kind in ("delivery", "effect", "delegation") and isinstance(item.content, dict):
            act_id = str(item.content.get("act") or "")
            if act_id:
                acts[act_id] = {
                    "kind": item.kind,
                    "executor": str(item.content.get("executor") or ""),
                    "destination": str(item.content.get("destination") or ""),
                    "fulfils": item.content.get("fulfils"),
                }
        elif item.kind == "outcome" and isinstance(item.content, dict):
            act_id = str(item.content.get("act") or "")
            verdict = str(item.content.get("outcome") or "uncertain")
            if act_id:
                outcome_rows.setdefault(act_id, []).append(
                    (item.outcome_seq, item.at, verdict, item.content.get("result")),
                )
        elif item.kind == "tool_call":
            if (parsed := parse_tool_call(item.content)) is not None:
                tool_calls.append(parsed)
        elif item.kind == "failure":
            if isinstance(item.content, list):
                failures.extend(str(r) for r in item.content if r)
            elif isinstance(item.content, str) and item.content:
                failures.append(item.content)
        elif item.kind == "silence":
            silences.append(item.content if isinstance(item.content, dict) else None)
        elif item.kind == "started":
            if isinstance(item.content, dict) and isinstance(item.content.get("by"), str):
                started_by = item.content["by"]
        elif item.kind == "handoff_note":
            # The note on the act that ended the pass stands; an earlier one was superseded.
            content = item.content if isinstance(item.content, dict) else {}
            ordinal = int(content.get("ordinal") or 0)
            if ordinal >= note_ordinal:
                handoff_note_id, note_ordinal = item.id, ordinal
        elif item.kind == "lost_tool":
            incomplete = True
        elif item.kind == "expression":
            has_expression = True
        elif item.kind == "spoken_line":
            spoke = spoke or (isinstance(item.content, dict) and bool(item.content.get("heard")))

    if started_by is None and intention_id is not None:
        started_by = intention_id

    latest_outcomes: dict[str, tuple[str, object]] = {}
    for act_id in acts:
        history = outcome_rows.get(act_id)
        if history:
            _, _, verdict, result = max(history, key=lambda entry: (entry[0], entry[1]))
            latest_outcomes[act_id] = (verdict, result)
        else:
            latest_outcomes[act_id] = ("uncertain", None)

    return _CollectedItems(
        acts, latest_outcomes, tool_calls, failures, silences,
        handoff_note_id, started_by, intention_id, incomplete, has_expression, spoke,
    )


def _deed_outcome(
    occasion: str, collected: _CollectedItems,
) -> tuple[DeedOutcome, str | None, bool]:
    answered = (
        collected.spoke or any(
            info["kind"] == "delivery"
            and info.get("fulfils") is not False
            and collected.latest_outcomes[act_id][0] == "done"
            for act_id, info in collected.acts.items()
        )
        # A look's private note alone is a call that sent nothing: its silence is on record.
        or (not collected.silences and any(map(_is_plain_local_reply, collected.tool_calls)))
    )
    end_reason: str | None = None
    outcome: DeedOutcome
    if any(r in _CUT_OFF_REASONS for r in collected.failures):
        outcome = "cut_off"
        end_reason = next(r for r in collected.failures if r in _CUT_OFF_REASONS)
    elif collected.failures and not answered:
        outcome = "failed"
        end_reason = collected.failures[0]
    elif answered:
        outcome = "answered"
    elif any(
        info["kind"] == "delivery" and collected.latest_outcomes[act_id][0] == "failed"
        for act_id, info in collected.acts.items()
    ):
        outcome = "failed"
    elif any(s and s.get("reason") in _VETO_SILENCE_REASONS for s in collected.silences):
        outcome = "failed"
        end_reason = next(
            str(s["reason"]) for s in collected.silences if s and s.get("reason")
        )
    elif occasion == "called":
        outcome = "failed"
    else:
        outcome = "silent"
        end_reason = next(
            (str(s["reason"]) for s in collected.silences if s and s.get("reason")), None,
        )
    return outcome, end_reason, answered


def fold_deed(
    unit: str, pass_id: str, proactive: bool, at: datetime, items: tuple[DeedItem, ...],
) -> FoldedDeed | None:
    """Fold stored pass items into one deed, or None when a pass left none."""
    del unit, at  # Deterministic from items alone so rebuild produces an identical row.
    if not items:
        return None
    occasion = (
        next((item.occasion for item in items if item.occasion), None)
        or ("proactive" if proactive else "called")
    )
    origin_room = next((item.room for item in items if item.room is not None), None)
    collected = _collect_items(items)
    if occasion == "wake":
        # A lost record may have been outside work, so it never reads as a graph-only wake.
        worked_outside = collected.incomplete or bool(collected.acts) or any(
            not str(call.get("tool") or "").startswith("graph_") and call.get("tool") != "tool_load"
            for call in collected.tool_calls
        )
        if not worked_outside:
            return None

    non_reply_tools = [call for call in collected.tool_calls if not _is_plain_local_reply(call)]
    non_delivery_acts = {
        aid: info for aid, info in collected.acts.items() if info["kind"] != "delivery"
    }
    bad_deliveries = [
        aid for aid, info in collected.acts.items()
        if info["kind"] == "delivery" and collected.latest_outcomes[aid][0] != "done"
    ]
    silence_has_reason = any(s is not None and s.get("reason") for s in collected.silences)
    outcome, end_reason, answered = _deed_outcome(occasion, collected)
    has_extra = (
        # A called pass that never answered failed, even when a crash left no failure item.
        (occasion == "called" and not answered) or
        # However a call ends, it leaves one.
        occasion == "live" or
        collected.handoff_note_id is not None or collected.incomplete or bool(collected.failures)
        or bool(non_delivery_acts) or bool(bad_deliveries) or bool(non_reply_tools)
        or collected.has_expression or silence_has_reason
        or (occasion == "called" and bool(collected.silences))
    )
    if not has_extra:
        return None

    terminal_delegations = sum(
        1 for aid, info in collected.acts.items()
        if info["kind"] == "delegation" and collected.latest_outcomes[aid][0] in ("done", "failed")
    )
    revision = 1 + terminal_delegations
    has_failure = (
        outcome in ("failed", "cut_off") or collected.incomplete or bool(collected.failures)
        or any(verdict == "failed" for verdict, _ in collected.latest_outcomes.values())
        or any(call.get("status") in _FAILED_TOOL_STATUSES for call in collected.tool_calls)
    )
    has_unfinished = (
        any(verdict == "uncertain" for verdict, _ in collected.latest_outcomes.values())
        or revision > 1
        or (any(_is_heads_up(call) for call in collected.tool_calls) and not answered)
    )
    needs_answer = collected.handoff_note_id is not None or has_failure or has_unfinished
    urgent = bool(
        proactive and (
            any(r in _URGENT_FAILURE_REASONS for r in collected.failures)
            or any(s and s.get("reason") in _URGENT_SILENCE_REASONS for s in collected.silences)
        )
    )
    text = _render_deed_text(
        occasion=occasion, acts=collected.acts, latest_outcomes=collected.latest_outcomes,
        non_reply_tools=non_reply_tools, outcome=outcome, end_reason=end_reason,
        incomplete=collected.incomplete, camera=_camera(items),
    )
    occurred_at = max(item.at for item in items)
    return FoldedDeed(
        pass_id=pass_id, room_key=origin_room or "", origin_room=origin_room,
        occasion=occasion, revision=revision, text=text, outcome=outcome,
        incomplete=collected.incomplete, needs_answer=needs_answer, urgent=urgent,
        started_by=collected.started_by, intention_id=collected.intention_id,
        handoff_note_id=collected.handoff_note_id,
        items=tuple(item.id for item in items),
        stimulus_items=tuple(
            item.id for item in items if item.kind not in ("handoff_note", "started")
        ),
        identities=tuple(sorted({p for item in items for p in item.identities if p})),
        occurred_at=occurred_at, asserted_at=occurred_at,
    )


def _camera(items: tuple[DeedItem, ...]) -> bool | None:
    """Whether the camera was on while something was said in a call; None where nobody can tell."""
    told = [item.content.get("camera") for item in items
            if item.kind == "spoken_line" and isinstance(item.content, dict)]
    if True in told:
        return True
    return False if told and None not in told else None


#: A camera that was on in a silence is in no line, so nothing more is said of one.
_CAMERA = {True: ", camera on at some time", False: ", camera not on while anybody spoke", None: ""}


def _render_deed_text(
    *,
    occasion: str,
    acts: dict[str, dict[str, Any]],
    latest_outcomes: dict[str, tuple[str, object]],
    non_reply_tools: list[dict[str, Any]],
    outcome: DeedOutcome,
    end_reason: str | None,
    incomplete: bool,
    camera: bool | None = None,
) -> str:
    prefix = {
        "called": "Called pass",
        "proactive": "Proactive pass",
        "live": f"Live call{_CAMERA[camera]}",
        "wake": "Reflection pass",
    }.get(occasion, "Pass")

    act_counts: Counter[tuple[str, str]] = Counter()
    executors_present: set[str] = set()
    # A document tool names what happened to the document; its act says only that it was written.
    wrote_document = any(call.get("tool") in _DOCUMENT_WRITES for call in non_reply_tools)
    used_outside = any(not call.get("native") for call in non_reply_tools)
    for act_id, info in acts.items():
        if info["kind"] == "delivery":
            verdict, _ = latest_outcomes[act_id]
            if verdict != "done":
                act_counts[("delivery", verdict)] += 1
            continue
        executors_present.add(info["executor"])
        if info["executor"] == "document.write" and wrote_document:
            continue
        verdict, result = latest_outcomes[act_id]
        if info["executor"] == "mcp.invoke" and used_outside and verdict != "uncertain":
            continue
        label = _act_label(info["kind"], info["executor"])
        act_counts[(label, _act_outcome_label(info["kind"], verdict, result))] += 1

    for call in non_reply_tools:
        # An outside server chooses its own tool names and statuses; neither is ever copied.
        tool = str(call.get("tool")) if call.get("native") else "outside tool"
        status = str(call.get("status"))
        if status not in _KNOWN_TOOL_STATUSES:
            status = "other"
        if tool == "subagent_create" and "subagent.launch" in executors_present:
            continue
        act_counts[(tool.replace("_", " "), status)] += 1

    clauses = [
        f"{count} {label} ({status})"
        for (label, status), count in sorted(act_counts.items())
    ]

    end_label = "cut off" if outcome == "cut_off" else outcome
    if end_reason and end_reason in _KNOWN_END_REASONS and outcome in ("failed", "cut_off"):
        ending = f"ended {end_label} ({end_reason})"
    elif outcome == "answered" and occasion == "proactive":
        ending = "something was sent"  # Nobody had asked, and no pass knows who answers it.
    else:
        ending = f"ended {end_label}"

    body = f"{', '.join(clauses)}; {ending}" if clauses else ending
    sentence = f"{prefix}: {body}."
    if incomplete:
        return f"{sentence} Record incomplete (lost tool call)."
    return sentence
