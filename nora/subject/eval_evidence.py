"""Private durable evidence for the existing eval CLI and OTel pipeline."""
from __future__ import annotations

import base64
import contextlib
import contextvars
import dataclasses
import hashlib
import json
import logging
import os
import stat
import subprocess
import threading
import time
import uuid
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from opentelemetry import baggage, context, trace
from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor, SynchronousMultiSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import Status, StatusCode

from nora.obs.eval_context import EVAL_CAPTURE_BAGGAGE, EVAL_EVIDENCE_KEY
from nora.obs.logging import SEVERITY_NUMBERS

_CURRENT: contextvars.ContextVar[RunEvidence | None] = contextvars.ContextVar(
    "eval_evidence", default=None)
_CASE: contextvars.ContextVar[str | None] = contextvars.ContextVar("eval_case", default=None)


class EvidenceError(RuntimeError):
    """A measurement whose evidence could not be kept must not pass."""


class _DeferredExport(SpanProcessor):
    """Retain spans until the isolated subject's network guard has closed."""

    def __init__(self, delegate: Any) -> None:
        self.delegate = delegate
        self.span_exporter = delegate.span_exporter
        self.pending = InMemorySpanExporter()

    def on_end(self, span: ReadableSpan) -> None:
        self.pending.export((span,))

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        spans = self.pending.get_finished_spans()
        self.pending.clear()
        for span in spans:
            self.delegate.on_end(span)
        return self.delegate.force_flush(timeout_millis)

    def shutdown(self) -> None:
        self.force_flush()
        self.delegate.shutdown()


class EvaluationExportError(RuntimeError):
    """Operator visibility is unavailable; semantic scoring cannot validate it."""


def evaluation_export(endpoint: str):
    """One authorized owner-local sink, never ambient SDK/cloud exporters.

    The operator selects the SigNoz collector through the trace endpoint. Host evals use
    its loopback publication; container evals use its fixed Compose alias.
    """
    from urllib.parse import urlsplit

    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult
    from opentelemetry.semconv._incubating.attributes.gen_ai_attributes import (
        GEN_AI_PROVIDER_NAME,
        GEN_AI_RESPONSE_MODEL,
    )
    from requests import Session

    try:
        url = urlsplit(endpoint)
        host = (url.hostname, url.port)
    except ValueError as exc:
        raise EvaluationExportError("invalid evaluation endpoint") from exc
    if (url.scheme != "http" or url.username or url.password or url.query or url.fragment
            or url.path != "/v1/traces"
            or host not in {
                ("127.0.0.1", 14318), ("localhost", 14318), ("::1", 14318),
                ("signoz-ingester", 4318)}):
        raise EvaluationExportError(
            "evaluation requires the configured owner-local SigNoz collector")
    session = Session()
    session.trust_env = False
    delegate = OTLPSpanExporter(endpoint=endpoint, session=session, timeout=10)

    class CheckedExport(SpanExporter):
        failed = False
        count = 0

        def export(self, spans):
            try:
                # OTel otherwise silently drops events/attributes at its limits.
                self.failed |= any(s.dropped_attributes or s.dropped_events
                                   or s.dropped_links or any(e.dropped_attributes for e in s.events)
                                   for s in spans)
                # The eval SDK mapper reads native message EVENTS; SigNoz AI
                # Thread reads ATTRIBUTES. Promote the SDK's own payload only on
                # the exported copy so both consumers retain their native input.
                import copy
                exported = []
                for span in spans:
                    selected = copy.copy(span)
                    attrs = dict(span.attributes or {})
                    for event in span.events:
                        if event.name == "gen_ai.client.inference.operation.details":
                            attrs.update(event.attributes or {})
                    if attrs.get("nora.model.served"):
                        attrs[GEN_AI_RESPONSE_MODEL] = attrs["nora.model.served"]
                    if attrs.get("nora.model.provider"):
                        attrs[GEN_AI_PROVIDER_NAME] = attrs["nora.model.provider"]
                    selected._attributes = attrs
                    exported.append(selected)
                result = delegate.export(exported)
                self.failed |= result is not SpanExportResult.SUCCESS
                self.count += len(spans)
                return result
            except Exception:  # noqa: BLE001 - exporter failure becomes invalid evidence
                self.failed = True
                return SpanExportResult.FAILURE

        def shutdown(self):
            delegate.shutdown()

        def check(self):
            if self.failed or not self.count:
                raise EvaluationExportError(
                    "evaluation capture/export unavailable or dropped; run invalid")

    return SimpleSpanProcessor(CheckedExport())


def evaluation_export_for(endpoint: str) -> Any:
    """Resolve the eval-facing export policy before opening private evidence."""
    try:
        return evaluation_export(endpoint)
    except EvaluationExportError as exc:
        raise EvidenceError("configured evaluation visibility unavailable") from exc


def current() -> RunEvidence | None:
    return _CURRENT.get()


def _json_value(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    if isinstance(value, bytes):
        return {"bytes_base64": base64.b64encode(value).decode(),
                "sha256": hashlib.sha256(value).hexdigest()}
    raise TypeError(f"unserializable eval evidence: {type(value).__name__}")


def fingerprint(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


class RunEvidence(SpanProcessor, logging.Handler):
    """Append/fsync before returning; a started case survives an interrupted run.

    The processor is attached to the SAME provider as the existing in-memory
    evaluator. Context propagation confines records to this run and its cases.
    The caller owns single-run isolation: capture swaps process-global tracing
    state and must not overlap another capture or runtime work in this process.
    """

    def __init__(self, *, run_id: str, metadata: Mapping[str, Any], lock_fd: int,
                 private_root: Path | None = None) -> None:
        logging.Handler.__init__(self)
        self.metadata = dict(metadata)
        self.metadata.update(lock_inode=os.fstat(lock_fd).st_ino, pid=os.getpid())
        root = private_root or Path(os.environ.get("NORA_EVAL_EXCHANGES") or (
            Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "nora/evals"))
        root = root.expanduser()
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = root.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise EvidenceError("eval evidence directory must be owned and private (0700)")
        self.path = root / f"{run_id}-{uuid.uuid4().hex[:8]}"
        self.path.mkdir(mode=0o700)
        self._fd = os.open(self.path / "events.jsonl", os.O_CREAT | os.O_EXCL | os.O_WRONLY
                           | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        self._write_lock = threading.RLock()
        self.failure: str | None = None
        self._open = True
        self._active: set[str] = set()
        self.run_id = run_id
        self.exit_code: int | None = None
        self._order = 0
        self._export = None

    def check(self) -> None:
        if self.failure:
            raise EvidenceError(self.failure)

    @property
    def case_id(self) -> str | None:
        return _CASE.get()

    def cursor(self) -> tuple[int, int]:
        """The durable order and byte offset before owned work starts."""
        with self._write_lock:
            self.check()
            return self._order, os.lseek(self._fd, 0, os.SEEK_END)

    def since(self, cursor: tuple[int, int]) -> list[dict[str, Any]]:
        """Read one complete append window without rescanning earlier cases."""
        with self._write_lock:
            self.check()
            events = read_events(self.path, after=cursor)
            if (events[-1]["order"] if events else cursor[0]) != self._order:
                raise EvidenceError("dropped_event")
            return events

    def retain(self, name: str, data: bytes) -> None:
        """Preserve diagnostic bytes without clearing a failed instrument."""
        if Path(name).name != name or name in {"", ".", ".."}:
            raise ValueError("evidence artifact requires a filename")
        fd = os.open(self.path / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())

    def record(self, kind: str, **payload: Any) -> None:
        self.check()
        if (self._export is not None and self._export.span_exporter.failed
                and kind in {"case_started", "call_started", "transport_started"}):
            raise EvidenceError("evaluation export failed; run invalid")
        row = {"kind": kind, "run_id": self.run_id, "case_id": _CASE.get(),
               "time_ns": time.time_ns(), **payload}
        span_context = trace.get_current_span().get_span_context()
        if span_context.is_valid:
            row.setdefault("trace_id", format(span_context.trace_id, "032x"))
            row.setdefault("span_id", format(span_context.span_id, "016x"))
        try:
            data = (json.dumps(row, ensure_ascii=False, default=_json_value) + "\n").encode()
            with self._write_lock:
                if not self._open:
                    raise OSError("eval evidence is already closed")
                self._order += 1
                row.update(order=self._order, event_id=f"e{self._order}")
                data = (json.dumps(row, ensure_ascii=False, default=_json_value) + "\n").encode()
                view = memoryview(data)
                while view:
                    written = os.write(self._fd, view)
                    if not written:
                        raise OSError("short eval evidence write")
                    view = view[written:]
                os.fsync(self._fd)
            if self._export is not None and kind not in {"span_started", "span_finished", "log"}:
                trace.get_current_span().add_event("nora.eval." + kind, {
                    "nora.eval.record": json.dumps(row, ensure_ascii=False, default=_json_value)})
        except (OSError, ValueError, TypeError) as exc:
            self.failure = f"eval evidence write failed ({type(exc).__name__}); run is invalid"
            raise EvidenceError(self.failure) from exc

    def on_start(self, span: Any, parent_context: Any = None) -> None:
        if current() is self:
            span.set_attribute("nora.eval.run_id", self.run_id)
            if _CASE.get():
                span.set_attribute("nora.eval.case_id", _CASE.get())
            self.record("span_started", **self._span(span))

    def on_end(self, span: ReadableSpan) -> None:
        if current() is self:
            self.record("span_finished", **self._span(span),
                        end_time=span.end_time, status=str(span.status.status_code),
                        events=[{"name": e.name, "timestamp": e.timestamp,
                                 "attributes": dict(e.attributes or {})} for e in span.events])

    @staticmethod
    def _span(span: Any) -> dict[str, Any]:
        ctx = span.get_span_context() if hasattr(span, "get_span_context") else span.context
        return {"name": span.name, "trace_id": format(ctx.trace_id, "032x"),
                "span_id": format(ctx.span_id, "016x"),
                "parent_span_id": format(span.parent.span_id, "016x") if span.parent else None,
                "start_time": span.start_time, "attributes": dict(span.attributes or {})}

    def emit(self, record: logging.LogRecord) -> None:
        if current() is self:
            severity = SEVERITY_NUMBERS.get(record.levelname)
            self.record("log", logger=record.name, level=record.levelname,
                        **({"severity_number": severity} if severity is not None else {}),
                        message=self.format(record))

    def shutdown(self) -> None:
        pass  # provider owns no file; the run context closes it after terminal evidence

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        self.check()
        return True

    @contextlib.contextmanager
    def case(self, name: str, *, input: Any, metadata: Any) -> Iterator[None]:
        case_id = uuid.uuid4().hex
        token = _CASE.set(case_id)
        self._active.add(case_id)
        try:
            with trace.get_tracer(__name__).start_as_current_span(
                    "eval.case", attributes={"nora.eval.case.name": name}):
                try:
                    self.record("case_started", name=name, input=input, metadata=metadata,
                                sample_sha256=hashlib.sha256(json.dumps(
                                    [input, metadata], default=_json_value, sort_keys=True
                                ).encode()).hexdigest())
                    yield
                    self.record("case_finished")
                except BaseException as exc:
                    if self.failure is None:
                        self.record("case_failed", error_type=type(exc).__name__)
                    raise
        finally:
            self._active.discard(case_id)
            _CASE.reset(token)

    def result(self, result: Any) -> None:
        self.record("case_result", result=result)

    @contextlib.contextmanager
    def capture(self, provider: Any, *, export: Any = None) -> Iterator[RunEvidence]:
        export = _DeferredExport(export) if export is not None else None
        self._export = export
        token = _CURRENT.set(self)
        capture_token = context.attach(context.set_value(
            EVAL_EVIDENCE_KEY, self.record, baggage.set_baggage(EVAL_CAPTURE_BAGGAGE, "true")))
        root_logger = logging.getLogger()
        original_processors = provider._active_span_processor
        original_entries = original_processors._span_processors
        original_max_events = provider._span_limits.max_events
        failed_recorded = False
        private_processors = SynchronousMultiSpanProcessor()
        for processor in original_processors._span_processors:
            if (isinstance(getattr(processor, "span_exporter", None), InMemorySpanExporter)
                    or (type(processor).__module__ == "strands_evals.telemetry.config"
                        and type(processor).__name__ == "_BaggageSpanProcessor")):
                private_processors.add_span_processor(processor)
        original_processors._span_processors = private_processors._span_processors
        if export is not None:
            private_processors.add_span_processor(export)
            original_processors._span_processors = private_processors._span_processors
        provider.add_span_processor(self)
        # Content-bearing SDK logs go only to this run's private handler.
        class PrivateOnly(logging.Filter):
            def filter(self, record: logging.LogRecord) -> bool:
                return current() is not self_evidence
        self_evidence = self
        privacy_filter = PrivateOnly()
        handlers = set(root_logger.handlers)
        if logging.lastResort:
            handlers.add(logging.lastResort)
        for logger in logging.Logger.manager.loggerDict.values():
            if isinstance(logger, logging.Logger):
                handlers.update(logger.handlers)
        for handler in handlers:
            handler.addFilter(privacy_filter)
        root_logger.addHandler(self)
        try:
            self.record("run_started", metadata=self.metadata)
            if export is not None and (
                    provider._span_limits.max_attribute_length is not None
                    or provider._span_limits.max_span_attribute_length is not None):
                raise EvidenceError("evaluation attribute truncation configured; run invalid")
            # OTel's BoundedList supports None (SpanLimits.UNSET) as unlimited.
            # Existing tracers share this limits object; do not replace it.
            provider._span_limits.max_events = None
            from nora.agent.telemetry import evaluation_content_format
            with (
                evaluation_content_format() if export is not None else contextlib.nullcontext(),
                trace.get_tracer(__name__).start_as_current_span(
                    "eval.run") as root,
            ):
                try:
                    if export is not None:
                        with trace.get_tracer(__name__).start_as_current_span(
                                "eval.export.preflight"):
                            pass
                        export.force_flush()
                        export.span_exporter.check()
                        self.record("run_metadata", metadata=self.metadata)
                    self.record("visibility", status="exporting" if export else "private_only")
                    yield self
                    self.check()
                    if export is not None:
                        export.force_flush()
                        export.span_exporter.check()
                    # Validate the prefix while the root is live. Only its own
                    # terminal is not yet due; all model/case/session guards hold.
                    events = read_events(self.path)
                    receipt = validate_events(events, require_terminal=False)
                    if receipt["status"] == "ERROR":
                        raise EvidenceError("incomplete_record")
                    if any(e["kind"] == "call_finished" and e.get("error_type")
                           and not e.get("retry") for e in events):
                        raise EvidenceError("model_error")
                    self.record("run_finished", exit_code=self.exit_code,
                                active_cases=sorted(self._active))
                    root.set_attribute("nora.eval.capture.status", "complete")
                    if self.exit_code is not None:
                        root.set_attribute("nora.eval.exit_code", self.exit_code)
                    root.set_attribute("nora.eval.export.status",
                                       "pending_root" if export else "private_only")
                except BaseException as exc:
                    root.set_attribute("nora.eval.capture.status", "failed")
                    root.set_status(Status(StatusCode.ERROR, "evaluation evidence unavailable"))
                    if self.failure is None:
                        self.record("run_failed", error_type=type(exc).__name__,
                                    exit_code=getattr(exc, "code", None),
                                    active_cases=sorted(self._active))
                        failed_recorded = True
                    raise
            if export is not None:
                export.force_flush()
                export.span_exporter.check()
                self.record("export_result", status="acknowledged")
            self.check()
        except BaseException as exc:
            if self.failure is None and not failed_recorded:
                # Root export may fail only AFTER it ends. An unreachable sink
                # cannot acknowledge that fact: retain the truthful private failure.
                self.record("run_failed", error_type=type(exc).__name__,
                            exit_code=getattr(exc, "code", None), active_cases=sorted(self._active))
            if isinstance(exc, EvaluationExportError):
                raise EvidenceError("evaluation export unavailable; run invalid") from exc
            raise
        finally:
            for handler in handlers:
                handler.removeFilter(privacy_filter)
            original_processors._span_processors = original_entries
            provider._span_limits.max_events = original_max_events
            root_logger.removeHandler(self)
            context.detach(capture_token)
            _CURRENT.reset(token)
            self._open = False
            os.close(self._fd)
            if export is not None:
                export.shutdown()
            # MultiSpanProcessor cannot remove processors. Closed ones remain
            # inert: current() can never select them on a later run.


def revision(root: Path) -> dict[str, Any]:
    def git(*args: str) -> bytes:
        return subprocess.check_output(  # noqa: S603 - fixed read-only git arguments
            ["git", "-C", str(root), *args], stderr=subprocess.DEVNULL)  # noqa: S607
    try:
        return {"head": git("rev-parse", "HEAD").decode().strip(),
                "diff_sha256": hashlib.sha256(git("diff", "HEAD", "--binary")).hexdigest(),
                "lockfile_sha256": fingerprint(root / "uv.lock")}
    except (OSError, subprocess.CalledProcessError):
        return {"head": None, "lockfile_sha256": fingerprint(root / "uv.lock")}


def read_events(path: Path, *, after: tuple[int, int] = (0, 0)) -> list[dict[str, Any]]:
    """Read the private append-only record; broken tails are evidence errors."""
    try:
        info = path.lstat()
        file_info = (path / "events.jsonl").lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077
                or not stat.S_ISREG(file_info.st_mode) or file_info.st_mode & 0o077):
            raise EvidenceError("non_private_record")
        order, offset = after
        if order < 0 or offset < 0:
            raise EvidenceError("invalid_event_cursor")
        with (path / "events.jsonl").open("rb") as file:
            file.seek(offset)
            events = [json.loads(line) for line in file]
    except (OSError, ValueError) as exc:
        raise EvidenceError("unreadable_record") from exc
    if [e.get("order") for e in events] != list(range(order + 1, order + len(events) + 1)):
        raise EvidenceError("dropped_event")
    return events


def validate_events(events: list[dict[str, Any]], *,
                    require_terminal: bool = True) -> dict[str, Any]:
    """Public receipt; the live prefix check defers only the run's own terminal."""
    causes: set[str] = set()
    pending: dict[tuple[Any, ...], int] = {}
    pairs = {"call_started": "call_finished", "tool_started": "tool_finished",
             "transport_started": "transport_finished", "invocation_started": "invocation_finished"}
    for event in events:
        kind = event["kind"]
        key: tuple[Any, ...] = (event.get("invocation_id"), event.get("attempt_id"))
        if kind.startswith("invocation_"):
            key = (event.get("invocation_id"),)
        if kind.startswith("tool_"):
            key += (event.get("tool", {}).get("toolUseId"),)
        if kind in pairs:
            marker = (pairs[kind], *key)
            pending[marker] = pending.get(marker, 0) + 1
        elif kind in pairs.values():
            marker = (kind, *key)
            if not pending.get(marker):
                causes.add("unmatched_event")
            else:
                pending[marker] -= 1
        if kind in {"transport_failed", "run_failed", "case_failed", "judge_error"}:
            causes.add("capture_interrupted")
        if kind == "decision_input" and event.get("truncated"):
            causes.add("truncated")
        if kind == "transport_response" and event.get("model_role") != "judge" and any(
            c.get("finish_reason") == "length"
            for c in event.get("response", {}).get("choices", [])
        ):
            causes.add("truncated")
        if kind == "judge_verdict" and (not event.get("verdict") or not event.get("reason")):
            causes.add("judge_incomplete")
    if any(pending.values()):
        causes.add("unmatched_event")
    if require_terminal and not any(
            e["kind"] in {"run_finished", "run_failed"} for e in events):
        causes.add("terminal_missing")
    transports = sum(e["kind"] == "transport_started" for e in events)
    requests = sum(e.get("name") == "nora.model.request" for e in events)
    if transports != requests:
        causes.add("request_capture_missing")
    starts = sum(e.get("name") == "nora.session.started" for e in events)
    ends = sum(e.get("name") == "nora.session.terminal" for e in events)
    if starts != ends:
        causes.add("terminal_missing")
    return {"status": "ERROR" if causes else "PASS", "causes": sorted(causes),
            "events": len(events)}
