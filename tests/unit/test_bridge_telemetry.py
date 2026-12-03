"""Bridge queue telemetry — the no-I/O half (tests/README.md: unit is
no-IO logic; the Redis/PG/collector halves live in
`tests/integration/test_bridge_observability.py`).

Every span assertion reads `exported_spans` — the production-sampler
provider — because «did the root admit» is an EXPORT question, not a
was-the-helper-called question.
"""

from __future__ import annotations

import json
import logging
from typing import get_args

import pytest
from opentelemetry import propagate, trace

from nora.platform.bridge import inspection
from nora.platform.bridge import telemetry as bt
from nora.testing.metrics import metric_readback

PLATFORM = "signal"


def _finished(exporter, name: str):
    found = [s for s in exporter.get_finished_spans() if s.name == name]
    assert len(found) == 1, f"expected one {name}, got {len(found)}"
    return found[0]


class TestLifecycleLog:
    def test_explicit_operation_reference_correlates_without_ambient_parent(
            self, caplog, exported_spans):
        with trace.get_tracer(__name__).start_as_current_span("send example") as span:
            carrier = bt.span_ref(span)
        with caplog.at_level(logging.INFO, "nora.platform.bridge.telemetry"):
            bt.lifecycle("enqueued", platform=PLATFORM, trace=carrier)
        span = _finished(exported_spans, "send example")
        record = caplog.records[-1]
        assert getattr(record, "trace_id", None) == f"{span.context.trace_id:032x}"
        assert getattr(record, "span_id", None) == f"{span.context.span_id:016x}"
        assert span.parent is None

    def test_allowlist_drops_everything_private(self, recorded_metrics, caplog):
        metric_readback()
        with caplog.at_level(logging.INFO, "nora.platform.bridge.telemetry"):
            bt.lifecycle(
                "enqueued", platform=PLATFORM,
                event_id="ev-3", stream_id="1-0", queued_ms=1700000000000,
                body="the message text", sender_id="+85290000110",
                account_key="acct", conversation_id="conv-9",
                payload={"raw": True}, exception=ValueError("x"),
            )
        rec = next(r for r in caplog.records
                   if r.message.startswith("bridge enqueued"))
        assert rec.event_id == "ev-3" and rec.stream_id == "1-0"
        assert rec.queued_ms == 1700000000000
        for dropped in ("body", "sender_id", "account_key",
                        "conversation_id", "payload", "exception"):
            assert not hasattr(rec, dropped), f"{dropped} leaked into the line"
        assert recorded_metrics.get('nora.bridge.queue.events',
                           platform=PLATFORM, event="enqueued") == 1

    def test_unknown_event_fails_loud(self):
        with pytest.raises(ValueError, match="unknown lifecycle event"):
            bt.lifecycle("enq", platform=PLATFORM)

    def test_failure_events_log_warning(self, caplog):
        with caplog.at_level(logging.DEBUG, "nora.platform.bridge.telemetry"):
            bt.lifecycle("attempt_failed", platform=PLATFORM,
                         event_id="e", reason="retryable_failure")
        rec = caplog.records[-1]
        assert rec.levelno == logging.WARNING

    def test_vocabulary_is_derived_once(self):
        assert frozenset(get_args(bt.LifecycleEvent)) == bt.LIFECYCLE_EVENTS
        assert frozenset(get_args(inspection.WorkOutcome)) == inspection.WORK_OUTCOMES
        assert frozenset(get_args(inspection.ActionOutcome)) == inspection.ACTION_OUTCOMES
        assert frozenset(
            get_args(inspection.InspectionResult)) == inspection.INSPECTION_RESULTS

    def test_inspection_result_is_exactly_the_three_states(self):
        # degradation is metadata on QueueInspection, never a fourth status
        assert get_args(inspection.InspectionResult) == (
            "ok", "nothing_found", "unavailable")


class TestFieldValuesAreSanitized:
    """The allowlist vets field NAMES; the values must also be safe — a
    non-primitive is dropped, never `str()`-ed (an exception's `__str__` is
    its message)."""

    def test_object_values_dropped_from_lifecycle(
            self, caplog, exported_spans):
        planted = RuntimeError("auth failed s3cr3t-value")
        with caplog.at_level(logging.INFO, "nora.platform.bridge.telemetry"):
            bt.lifecycle("enqueued", platform=PLATFORM,
                         event_id=planted, reason=planted)
        rec = next(r for r in caplog.records
                   if r.message.startswith("bridge enqueued"))
        assert not hasattr(rec, "event_id")
        assert not hasattr(rec, "reason")
        assert "s3cr3t" not in caplog.text

    def test_lifecycle_serializes_through_the_production_json_pipeline(
            self, capsys):
        """caplog proves the field allowlist; THIS proves the line survives
        the real structlog formatter as JSON — safe context in, unsafe
        context out, with the redactor OFF (empty `secrets`) so it cannot be
        what saved us."""
        from nora.obs.logging import setup_logging
        root = logging.getLogger()
        saved = root.handlers[:]
        setup_logging(level="INFO", secrets=[])
        try:
            bt.lifecycle("enqueued", platform=PLATFORM,
                         event_id="ev-json", stream_id="1-7",
                         queued_ms=99, body="raw body text",
                         sender_id="+85290000112")
        finally:
            for h in root.handlers[:]:
                root.removeHandler(h)
                h.close()
            for h in saved:
                root.addHandler(h)
        out = capsys.readouterr().out
        line = json.loads(
            next(ln for ln in out.splitlines() if "enqueued" in ln))
        # `queue_event` survives the pipeline; a bare `event` key would have
        # been eaten by structlog's EventRenamer into `message`
        assert line["queue_event"] == "enqueued"
        assert line["message"] == "bridge enqueued"
        assert line["event_id"] == "ev-json"
        assert line["stream_id"] == "1-7"
        assert line["queued_ms"] == 99
        assert line["platform"] == PLATFORM
        assert "body" not in line and "sender_id" not in line
        assert "raw body text" not in out and "+85290000112" not in out


# --------------------------------------------------------------------------
# RecordedMetrics helpers + priming
# --------------------------------------------------------------------------

class TestAttemptRecord:
    def test_identity_is_the_claim_fence(self):
        assert bt.attempt_identity(42, 3) == "w-42:3"

    def test_record_round_trips_to_a_link(self, exported_spans):
        with trace.get_tracer(__name__).start_as_current_span("send example") as span:
            carrier = bt.span_ref(span)
        ctx = trace.get_current_span(propagate.extract(carrier)).get_span_context()
        ref = {"trace_id": f"{ctx.trace_id:032x}",
               "span_id": f"{ctx.span_id:016x}",
               "traceparent": carrier["traceparent"]}
        rec = bt.attempt_record(generation=1, attempt_id="w-9:1",
                                ref=ref, started_ms=100)
        assert (
            trace.get_current_span(propagate.extract(rec)).get_span_context().trace_id
            == ctx.trace_id
        )
        assert bt.last_attempt({"telemetry_last_attempt": rec}) == rec
        assert bt.last_attempt({}) is None
        assert bt.last_attempt(None) is None

    async def test_write_failure_is_unavailable_not_fenced(self, caplog):
        """A dead engine is telemetry loss (`unavailable`), NOT a stale
        fence — the integrator must never cancel work on it. The debug line
        carries the exception TYPE only; its message would carry internals.
        """
        class _DeadBegin:
            async def __aenter__(self):
                raise RuntimeError("db down — dsn u:p@h/db s3cr3t-db")

            async def __aexit__(self, *a):
                return False

        class _DeadEngine:
            def begin(self):
                return _DeadBegin()

        with caplog.at_level(logging.DEBUG,
                             "nora.platform.bridge.telemetry"):
            result = await bt.record_attempt_started(
                _DeadEngine(), work_id=1, generation=1, record={})
        assert result == "unavailable"
        assert "s3cr3t" not in caplog.text and "u:p@h" not in caplog.text
        assert "Traceback" not in caplog.text   # no exc_info anywhere
        assert "RuntimeError" in caplog.text    # the TYPE survived

    def test_finished_fields_merge_for_the_fenced_write(self):
        rec = {"generation": 2, "attempt_id": "w-1:2", "traceparent": "t",
               "started_ms": 10}
        out = bt.attempt_finished_fields(
            2, record=rec, outcome="done", finished_ms=99,
            reason="completed")
        assert out["telemetry_last_attempt"]["finished_ms"] == 99
        assert out["telemetry_attempt_2"]["outcome"] == "done"
        assert out["telemetry_attempt_2"]["started_ms"] == 10
