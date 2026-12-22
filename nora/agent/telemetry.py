"""Expose Strands telemetry without leaking SDK imports into callers."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, nullcontext
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.sampling import Sampler
from opentelemetry.trace import Span
from strands.telemetry import StrandsTelemetry
from strands.telemetry.tracer import get_tracer, serialize
from strands.types.content import Message, Messages
from strands.types.event_loop import Metrics, StopReason, Usage

from ..obs.tracing import TraceIdentityProcessor
from .eval_span import REQUEST_PROBE, add_eval_event, capture_active
from .replay_capture import (
    current_attempt,
    current_invocation,
    model_attempt,
    reasoning_dropped,
    record,
)

log = logging.getLogger("nora.agent.telemetry")

# Translate open-ended provider finish reasons into the SDK's closed stop vocabulary. Unmapped
# values fall back to end_turn: a stop reason is span metadata, never control flow.
_STOP_REASON_FROM_FINISH_REASON: dict[str, StopReason] = {
    "stop": "end_turn",
    "length": "max_tokens",
    "content_filter": "content_filtered",
    "tool_calls": "end_turn",
    "function_call": "end_turn",
}


def setup_agent_tracing(
    *, sampler: Sampler, service_name: str, exporter: str, endpoint: str,
    headers_env: str, credentials: dict[str, str] | None = None,
    service_version: str = "", environment: str = "",
) -> None:
    """Keep Nora's sampler and explicitly register the supplied provider because Strands skips
    global registration for injected providers."""
    if exporter not in ("console", "file", "otlp_http"):
        raise ValueError(f"unknown tracing exporter: {exporter!r}")
    resource_attrs: dict[str, str] = {"service.name": service_name}
    # The installed artifact and the deployment, on every span in the process —
    # what "is this new since the last deploy" and "which deployment produced
    # this trace" are answered from. Empty means unknown, never a guessed SHA.
    if service_version:
        resource_attrs["service.version"] = service_version
    if environment:
        resource_attrs["deployment.environment"] = environment
    provider = TracerProvider(
        resource=Resource.create(resource_attrs),
        sampler=sampler,
    )
    # Stamp the provider first so all processors see the attributes even on SDK-created spans.
    provider.add_span_processor(TraceIdentityProcessor())
    # The Sentry bridge rides the SAME provider, so an error event carries the
    # trace/span ids this process exports — never a second provider or sampler.
    from ..obs.errors import otel_span_processor

    _sentry_bridge = otel_span_processor()
    if _sentry_bridge is not None:
        provider.add_span_processor(_sentry_bridge)
    telemetry = StrandsTelemetry(tracer_provider=provider)
    if exporter == "console":
        telemetry.setup_console_exporter()
    elif exporter == "file":
        # The handle must outlive this function — the exporter writes to it
        # for the process's life — so `with open(...)` (which would close it
        # here) is the wrong shape, not the one SIM115 is asking for.
        telemetry.setup_console_exporter(
            out=open(endpoint, "a", encoding="utf-8"),  # noqa: SIM115
        )
    else:
        # Resolve OTLP header values from environment names without coupling telemetry to deployment
        # settings.
        from ..obs.tracing import resolve_otlp_headers

        telemetry.setup_otlp_exporter(
            endpoint=endpoint, headers=resolve_otlp_headers(headers_env, credentials),
        )

    # Register globally last, after attaching exporters, because Strands skips this step for
    # supplied providers.
    trace.set_tracer_provider(provider)


def start_raw_model_span(
    *, messages: Messages, model_id: str,
    system_prompt: str | None = None,
    custom_trace_attributes: Mapping[str, Any] | None = None,
    provider: str = "",
) -> Span | None:
    """Trace raw completions without allowing instrumentation failures to affect grading. Returns
    None on any failure; the end functions treat None as nothing to close."""
    try:
        attributes = dict(custom_trace_attributes or {})
        if provider:
            attributes["gen_ai.provider.name"] = provider
        return get_tracer().start_model_invoke_span(
            messages=messages, model_id=model_id, system_prompt=system_prompt,
            custom_trace_attributes=attributes or None,
        )
    except Exception:
        log.debug("raw model span could not start; continuing untraced", exc_info=True)
        return None


def end_raw_model_span(
    *, span: Span | None, content: str, finish_reason: str,
    input_tokens: int | None = None, output_tokens: int | None = None,
    total_tokens: int | None = None, latency_seconds: float | None = None,
    response_model: str = "", provider: str = "",
) -> None:
    """Close a raw span with SDK-compatible output and usage. A missing span or tracer failure must
    never invalidate a model verdict."""
    if span is None:
        return
    try:
        if provider:
            span.set_attribute("gen_ai.provider.name", provider)
        if response_model and response_model != "":
            span.set_attribute("gen_ai.response.model", response_model)
        stop_reason = _STOP_REASON_FROM_FINISH_REASON.get(finish_reason, "end_turn")
        message: Message = {"role": "assistant", "content": [{"text": content}]}
        if (
            input_tokens is not None
            and output_tokens is not None
            and total_tokens is not None
        ):
            usage: Usage = {
                "inputTokens": input_tokens,
                "outputTokens": output_tokens,
                "totalTokens": total_tokens,
            }
            metrics: Metrics = {
                "latencyMs": int((latency_seconds or 0.0) * 1000),
            }
            get_tracer().end_model_invoke_span(
                span=span, message=message, usage=usage, metrics=metrics,
                stop_reason=stop_reason,
            )
            return
        # Report only observed counts because a missing usage field is unknown.
        tracer = get_tracer()
        if tracer.use_latest_genai_conventions:
            parts = tracer._map_content_blocks_to_otel_parts(message["content"])
            output = serialize([
                {"role": message["role"], "parts": parts,
                 "finish_reason": str(stop_reason)}
            ])
            tracer._add_event(
                span, "gen_ai.client.inference.operation.details",
                {"gen_ai.output.messages": tracer._redact(
                    "gen_ai.output.messages", output)},
                to_span_attributes=tracer._span_attributes_only,
            )
        else:
            tracer._add_event(
                span, "gen_ai.choice",
                {"finish_reason": str(stop_reason),
                 "message": tracer._redact(
                     "gen_ai.output.messages", serialize(message["content"]))},
            )
        end_attrs: dict[str, Any] = {}
        if input_tokens is not None:
            end_attrs["gen_ai.usage.prompt_tokens"] = input_tokens
            end_attrs["gen_ai.usage.input_tokens"] = input_tokens
        if output_tokens is not None:
            end_attrs["gen_ai.usage.completion_tokens"] = output_tokens
            end_attrs["gen_ai.usage.output_tokens"] = output_tokens
        if total_tokens is not None:
            end_attrs["gen_ai.usage.total_tokens"] = total_tokens
        if latency_seconds is not None and latency_seconds > 0:
            end_attrs["gen_ai.server.request.duration"] = int(latency_seconds * 1000)
        tracer._end_span(span, end_attrs or None)
    except Exception:
        log.debug("raw model span could not end cleanly", exc_info=True)


def end_raw_model_span_with_error(
    *, span: Span | None, error_message: str, exception: BaseException | None = None,
) -> None:
    """Close the span even when a raw completion fails before producing a message. The caller
    re-raises the original exception, so nothing here may replace or swallow it."""
    if span is None:
        return
    try:
        get_tracer()._end_span(
            span, error_message=_model_error(exception) if exception is not None else error_message,
        )
    except Exception:
        log.debug("raw model span error not recorded", exc_info=True)


class RawSpanRecorder:
    """Inject span recording into vision without importing higher layers there."""

    def start(
        self, *, messages: list, model_id: str, provider: str = "",
    ) -> Span | None:
        # The gen_ai attribute NAMES stay inside this module (the dialect gate
        # in tests/architecture forbids them elsewhere); the provider VALUE is
        # the caller's to declare.
        attrs: dict[str, Any] = {}
        if provider:
            attrs["gen_ai.provider.name"] = provider
        return start_raw_model_span(
            messages=messages, model_id=model_id,
            custom_trace_attributes=attrs or None,
        )

    def finish(
        self, span: Any, *, content: str, finish_reason: str,
        input_tokens: int | None = None, output_tokens: int | None = None,
        total_tokens: int | None = None, latency_seconds: float | None = None,
        response_model: str = "", provider: str = "",
    ) -> None:
        end_raw_model_span(
            span=span, content=content, finish_reason=finish_reason,
            input_tokens=input_tokens, output_tokens=output_tokens,
            total_tokens=total_tokens, latency_seconds=latency_seconds,
            response_model=response_model, provider=provider,
        )

    def fail(self, span: Any, *, error: BaseException) -> None:
        # `CancelledError` arrives here on outer wait_for timeouts; it is a
        # BaseException, so the span carries its NAME — the strands error
        # payload only takes an Exception.
        end_raw_model_span_with_error(
            span=span, error_message=type(error).__name__,
            exception=error if isinstance(error, Exception) else None,
        )


@contextmanager
def timed() -> Iterator[Callable[[], float]]:
    """Read elapsed seconds on demand so the caller can record latency at completion."""
    start = time.monotonic()
    yield lambda: time.monotonic() - start


_REQUEST_PROBE = REQUEST_PROBE


def active_model_span() -> bool:
    return (getattr(trace.get_current_span(), "attributes", None) or {}).get(
        "gen_ai.operation.name") == "chat"


@contextmanager
def use_model_span(span: Span | None) -> Iterator[None]:
    with trace.use_span(span, end_on_exit=False, record_exception=False,
                        set_status_on_exception=False) if span is not None else nullcontext():
        yield


def _exception_chain(error: BaseException) -> Iterator[BaseException]:
    """Visit each exception once, following explicit causes before contexts."""
    pending: list[BaseException | None] = [error]
    visited: set[int] = set()
    while pending:
        current = pending.pop()
        if current is None or id(current) in visited:
            continue
        visited.add(id(current))
        yield current
        pending.extend((current.__context__, current.__cause__))


def _model_error(error: BaseException) -> str:
    name = type(error).__name__
    for cause in _exception_chain(error):
        status = getattr(cause, "status_code", None)
        if type(status) is not int:
            response = getattr(cause, "response", None)
            status = (response.get("ResponseMetadata", {}).get("HTTPStatusCode")
                      if isinstance(response, dict)  # botocore's error shape
                      else getattr(response, "status_code", None))
        if type(status) is int:
            return f"{name} (HTTP {status})"
    return name


def _provider_span_failure(span: Span, error: BaseException) -> bool:
    operation = (getattr(span, "attributes", None) or {}).get("gen_ai.operation.name")
    trace_id = span.get_span_context().trace_id
    if operation == "chat":
        # The SDK may wrap this failure before ending the enclosing spans.
        error.__dict__["_nora_provider_error_trace"] = trace_id
        return True
    if operation in {"execute_event_loop_cycle", "invoke_agent"}:
        return any(cause.__dict__.get("_nora_provider_error_trace") == trace_id
                   for cause in _exception_chain(error))
    return False


def protect_strands_telemetry() -> None:
    tracer = get_tracer()
    end = tracer._end_span
    if getattr(end, "_nora_error_policy", False):
        return

    def end_with_safe_error(span, attributes=None, error=None, error_message=None):
        if error is not None and not capture_active() and _provider_span_failure(span, error):
            end(span, attributes, error_message=_model_error(error))
        else:
            end(span, attributes, error, error_message)

    end_with_safe_error._nora_error_policy = True  # type: ignore[attr-defined]
    tracer._end_span = end_with_safe_error  # type: ignore[method-assign]


async def forward_structured_output(
    model_method: Any,
    output_model: Any,
    prompt: Any,
    *,
    system_prompt: Any = None,
    model_id: str = "",
    **kwargs: Any,
):
    """Forward one provider structured-output stream inside its own public span shell."""
    from .replay_capture import structured_wire_slot

    captured = capture_active()
    span = start_raw_model_span(
        messages=prompt if captured else [], model_id=model_id,
        system_prompt=system_prompt if captured else None,
        custom_trace_attributes={"nora.model.method": "parse"} if captured else None)
    output = None
    slot_context = structured_wire_slot() if captured else nullcontext()
    try:
        with slot_context as slot, model_attempt() if captured else nullcontext():
            with use_model_span(span):
                async for event in model_method(
                    output_model, prompt, system_prompt=system_prompt, **kwargs
                ):
                    if "output" in event:
                        output = event["output"]
                    yield event
            wire = slot.get("response", {}) if isinstance(slot, dict) else {}
            if not captured:
                if span is not None:
                    span.end()
                return
            choices = wire.get("choices") or []
            message = choices[0].get("message", {}) if choices else {}
            usage = wire.get("usage") or {}
            dump = getattr(output, "model_dump_json", None)
            content = message.get("content") or (dump() if callable(dump) else str(output or ""))
            end_raw_model_span(
                span=span,
                content=content,
                finish_reason=choices[0].get("finish_reason", "") if choices else "",
                input_tokens=usage.get("prompt_tokens"),
                output_tokens=usage.get("completion_tokens"),
                total_tokens=usage.get("total_tokens"),
            )
    except BaseException as exc:
        end_raw_model_span_with_error(
            span=span, error_message=type(exc).__name__, exception=exc
        )
        raise
    finally:
        # A consumer that abandons the async generator still closes the shell.
        if span is not None and span.is_recording():
            span.end()


def record_eval_model_wire(body: bytes, *, transport_attempt_id: str) -> None:
    """Record the dispatched bytes, stripping credential fields when present."""
    if not capture_active():
        return
    serialized = body.decode("utf-8", "replace")
    try:
        request = json.loads(serialized)
    except ValueError:
        request = None
    forbidden = {"api_key", "extra_headers", "headers", "authorization"}
    if isinstance(request, dict) and forbidden.intersection(request):
        request = {key: value for key, value in request.items() if key not in forbidden}
        serialized = json.dumps(request, ensure_ascii=False)
    attributes = {"nora.model.request.body": serialized,
                  "transport_attempt_id": transport_attempt_id}
    record("event", name="nora.model.request", attributes=attributes)
    identity = {"invocation_id": current_invocation(), "attempt_id": current_attempt()}
    add_eval_event("nora.model.request", {**identity, **attributes})
    if current_attempt() is not None:
        add_eval_event("reasoning_carry", {
            **identity, "dropped_blocks": reasoning_dropped(),
        })
    span = trace.get_current_span()
    span_attributes = getattr(span, "attributes", None) or {}
    if isinstance(request, dict) and span_attributes.get("nora.eval.run_id"):
        span.set_attribute("gen_ai.tool.definitions", json.dumps(request.get("tools", [])))


class EvaluationExportError(RuntimeError):
    """Operator visibility is unavailable; semantic scoring cannot validate it."""


def evaluation_export(tracing: Mapping[str, Any]):
    """One authorized owner-local sink, never ambient SDK/cloud exporters.

    The deployment config selects the existing SigNoz collector. Host evals use
    its loopback publication; container evals use its fixed Compose alias.
    """
    from urllib.parse import urlsplit

    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult

    from ..obs.tracing import resolve_otlp_headers

    endpoint = str(tracing.get("endpoint", ""))
    url = urlsplit(endpoint)
    if (not tracing.get("enabled") or tracing.get("exporter") != "otlp_http"
            or url.scheme != "http" or url.username or url.password or url.query or url.fragment
            or url.path != "/v1/traces"
            or (url.hostname, url.port) not in {
                ("127.0.0.1", 14318), ("localhost", 14318), ("::1", 14318),
                ("signoz-ingester", 4318)}):
        raise EvaluationExportError(
            "evaluation requires the configured owner-local SigNoz collector")
    delegate = OTLPSpanExporter(endpoint=endpoint, headers=resolve_otlp_headers(
        str(tracing.get("headers_env", ""))), timeout=10)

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
                        attrs["gen_ai.response.model"] = attrs["nora.model.served"]
                    if attrs.get("nora.model.provider"):
                        attrs["gen_ai.provider.name"] = attrs["nora.model.provider"]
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


@contextmanager
def evaluation_content_format() -> Iterator[None]:
    """Select the installed SDK's readable GenAI format for the isolated run."""
    tracer = get_tracer()
    fields = {name: getattr(tracer, name) for name in (
        "use_latest_genai_conventions", "_span_attributes_only", "_include_tool_definitions",
        "_redaction_enabled")}
    try:
        tracer.use_latest_genai_conventions = True
        tracer._span_attributes_only = False
        tracer._include_tool_definitions = True
        # Full evaluation content is authorized only inside the gated sink context.
        tracer._redaction_enabled = False
        yield
    finally:
        for name, value in fields.items():
            setattr(tracer, name, value)
