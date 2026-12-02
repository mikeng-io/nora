"""The queue lifecycle log vocabulary and durable attempt record."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from typing import Any, Literal, get_args

import sqlalchemy as sa
from opentelemetry import propagate
from opentelemetry import trace as otel_trace
from opentelemetry.metrics import get_meter
from opentelemetry.trace import Span

BRIDGE_QUEUE_EVENTS = get_meter(__name__).create_counter("nora.bridge.queue.events")

log = logging.getLogger("nora.platform.bridge.telemetry")

# ---------------------------------------------------------------------------
# Closed vocabularies — derived once by `get_args`, the same rule every label
# vocabulary in this repo follows (the help text in `the instrument declaration`
# names these Literals rather than restating their contents).
# ---------------------------------------------------------------------------

#: Every per-event JSON lifecycle line carries one of these `event` names
#: (docs/design/platform/README.md). The same vocabulary is
#: the `event` label of `nora_bridge_queue_events_total`.
LifecycleEvent = Literal[
    "captured", "enqueued", "duplicate_suppressed", "claimed", "reclaimed",
    "attempt_started", "deferred", "attempt_failed", "delivery_started",
    "delivery_confirmed", "delivery_uncertain", "completed",
    "intentional_silence", "failed_retained", "acked", "ack_failed",
]
LIFECYCLE_EVENTS: frozenset[str] = frozenset(get_args(LifecycleEvent))

#: `record_attempt_started`'s answer — the two non-successes are DIFFERENT
#: failures and the caller must not conflate them:
#:
#: * `fenced` — the generation fence rejected the write: the row moved to a
#:   newer attempt (the same fence the claim path uses). The caller's own
#:   claim logic decides what a stale fence means for the work; it is NOT a
#:   telemetry failure.
#: * `unavailable` — the write itself failed: telemetry is lost and the
#:   work proceeds untraced. Never cancel an attempt on this alone.
AttemptWriteResult = Literal["written", "fenced", "unavailable"]

# ---------------------------------------------------------------------------
# The lifecycle-log field allowlist. Anything not named here is DROPPED before
# the line is written — this is the wall that keeps bodies, raw
# platform/conversation/sender/account ids, secrets and SDK exception text out
# of the JSON stream (docs/design/platform/README.md). Event identity is the opaque
# `event_id`; source identity is hashed upstream and NEVER appears.
# ---------------------------------------------------------------------------

_SAFE_LOG_FIELDS: frozenset[str] = frozenset({
    "event_id", "stream", "stream_id", "attempt_id", "action_id", "tag_id",
    "owner_generation", "platform", "kind", "phase", "reason", "outcome",
    "state", "sent_ms", "received_ms", "queued_ms", "enqueued_ms",
    "started_ms", "finished_ms", "queue_wait_ms", "duration_ms", "idle_ms",
    "trace_id", "span_id", "producer_trace_id", "producer_span_id",
    "prev_trace_id", "prev_span_id", "attempts", "ordinal", "consumer",
})

#: Failure-shaped events log a WARNING; the rest log INFO. Severity is an
#: event property, not a per-callsite editorial choice.
_EVENT_LEVELS: dict[str, int] = {
    "attempt_failed": logging.WARNING,
    "delivery_uncertain": logging.WARNING,
    "failed_retained": logging.WARNING,
    "ack_failed": logging.WARNING,
}


# ---------------------------------------------------------------------------
# Trace reference fields persisted beside a fenced attempt and attached to logs.
# ---------------------------------------------------------------------------

def span_ref(span: Span) -> dict[str, str]:
    context = span.get_span_context()
    if not context.is_valid:
        return {}
    carrier: dict[str, str] = {}
    propagate.inject(carrier, context=otel_trace.set_span_in_context(span))
    return {
        **{key: value for key, value in carrier.items() if key in ("traceparent", "tracestate")},
        "trace_id": otel_trace.format_trace_id(context.trace_id),
        "span_id": otel_trace.format_span_id(context.span_id),
    }


def lifecycle(event: LifecycleEvent, *, platform: str,
              level: int | None = None, trace: Mapping[str, Any] | None = None,
              **fields: object) -> None:
    """One allowlisted JSON line + one `nora_bridge_queue_events_total` tick.

    The line and the counter answer different questions — the line is the
    forensic record of THIS transition (`docker logs`), the counter is the
    aggregate (`how many reclaims`). Passing an unsafe field costs only that
    field: the allowlist drops it rather than the line.
    """
    if event not in LIFECYCLE_EVENTS:
        raise ValueError(f"unknown lifecycle event {event!r}")
    try:
        # `event` is structlog's RESERVED message slot — `EventRenamer`
        # rewrites it into `message`, so the same name would eat the field.
        # `queue_event` carries the vocabulary name through the pipeline.
        safe: dict[str, object] = {"queue_event": event,
                                   "platform": platform}
        carrier = {key: value for key, value in (trace or {}).items()
                   if key in ("traceparent", "tracestate") and isinstance(value, str)}
        if carrier:
            parent = propagate.extract(carrier)
            ctx = otel_trace.get_current_span(parent).get_span_context()
            if ctx.is_valid:
                safe.update(trace_id=otel_trace.format_trace_id(ctx.trace_id),
                            span_id=otel_trace.format_span_id(ctx.span_id))
        for key, value in fields.items():
            if key not in _SAFE_LOG_FIELDS or value is None:
                continue
            # safe scalars only — `str()` on an exception would carry its
            # message through an allowlisted field NAME
            if isinstance(value, (str, bool, int, float)):
                safe[key] = value
        log.log(level if level is not None
                else _EVENT_LEVELS.get(event, logging.INFO),
                f"bridge {event}", extra=safe)
    except Exception as exc:  # noqa: BLE001 — telemetry is never load-bearing; type name logged, message withheld
        log.debug("bridge lifecycle line %s not emitted (%s)",
                  event, type(exc).__name__)
    BRIDGE_QUEUE_EVENTS.add(1, {"platform": platform, "event": event})


def attempt_identity(work_id: int, generation: int) -> str:
    """The durable attempt id — `(work.id, generation)`, the existing claim
    fence. No invented uuid: the row already proves uniqueness."""
    return f"w-{work_id}:{generation}"


def attempt_record(*, generation: int, attempt_id: str,
                   ref: Mapping[str, str], started_ms: int) -> dict[str, Any]:
    """The record persisted BEFORE the work runs — `ref` is `span_ref`'s
    output for the attempt's own span."""
    return {"generation": generation, "attempt_id": attempt_id,
            "trace_id": ref.get("trace_id", ""),
            "span_id": ref.get("span_id", ""),
            "traceparent": ref.get("traceparent", ""),
            "started_ms": started_ms}


async def record_attempt_started(engine: Any, *, work_id: int,
                                 generation: int,
                                 record: Mapping[str, Any]
                                 ) -> AttemptWriteResult:
    """Persist the attempt record on the `bridge_work` receipt BEFORE the
    work runs — fenced by `generation`, so a stale owner cannot overwrite the
    live attempt's link target.

    Stored under `telemetry_attempt_<generation>` (a NEW top-level result key
    per attempt, so the `finish_work`-shaped shallow `||` merge never clobbers
    an earlier attempt) and mirrored at `telemetry_last_attempt` for the
    O(1) previous-attempt read. Never raises. The result distinguishes the
    two failures (`AttemptWriteResult`): `fenced` is the claim fence
    answering "not yours", `unavailable` is telemetry loss — the work
    proceeds either way, and an `unavailable` write is NEVER a reason to
    cancel the attempt.
    """
    patch = json.dumps({f"telemetry_attempt_{generation}": dict(record),
                        "telemetry_last_attempt": dict(record)})
    try:
        async with engine.begin() as conn:
            res = await conn.execute(sa.text(
                "UPDATE bridge_work SET"
                " result = COALESCE(result, '{}'::jsonb) || CAST(:patch AS jsonb),"
                " updated_at = now()"
                " WHERE id = :id AND generation = :g"),
                {"patch": patch, "id": work_id, "g": generation})
            return "written" if res.rowcount == 1 else "fenced"
    except Exception as exc:  # noqa: BLE001 — telemetry is never load-bearing; type name logged, message withheld
        log.debug("attempt record write failed for work %s "
                  "(proceeds untraced; %s)", work_id, type(exc).__name__)
        return "unavailable"


def attempt_finished_fields(generation: int, *, record: Mapping[str, Any],
                            outcome: str, finished_ms: int,
                            reason: str | None = None) -> dict[str, Any]:
    """The result-dict fragment a caller merges into `finish_work`'s `result`
    in the SAME fenced write — the completed attempt record re-emitted whole
    (`started` fields plus `finished_ms`/`outcome`/`reason`), and
    `telemetry_last_attempt` pointed at it.
    """
    done = {**dict(record), "outcome": outcome, "finished_ms": finished_ms}
    if reason is not None:
        done["reason"] = reason
    return {f"telemetry_attempt_{generation}": done,
            "telemetry_last_attempt": done}


def last_attempt(work_result: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The previous attempt's persisted record from a claimed work row's
    `result`, or `None` — a fresh first attempt, or one whose predecessor's
    write was lost (linked as absent, never guessed)."""
    if not work_result:
        return None
    rec = work_result.get("telemetry_last_attempt")
    return dict(rec) if isinstance(rec, dict) else None
