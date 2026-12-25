"""Keep OpenTelemetry sampling, spans and context here. The composition root passes the sampler to
the agent layer because importing the SDK setup from here would reverse the dependency. Pure
OpenTelemetry: no strands import, which only nora/agent may make."""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal, TypeVar, get_args

from opentelemetry import baggage, trace
from opentelemetry import context as otel_context
from opentelemetry.context import Context
from opentelemetry.sdk.trace import SpanProcessor
from opentelemetry.sdk.trace.sampling import (
    Decision,
    ParentBased,
    Sampler,
    SamplingResult,
)
from opentelemetry.trace import Link, SpanKind, Status, StatusCode
from opentelemetry.trace.span import TraceState
from opentelemetry.util.re import parse_env_headers
from opentelemetry.util.types import Attributes

from nora.secret import resolve

from .span_content import request_as_told
from .trace_context import CHOSEN, ChoosesTraces

log = logging.getLogger("nora.tracing")
# The library quotes a header that it cannot read, credential and all.
logging.getLogger(parse_env_headers.__module__).addFilter(lambda _record: False)

# Private, process-local context; never propagated as network baggage.
EVAL_EVIDENCE_KEY = "nora.eval.evidence"


def eval_capture_enabled() -> bool:
    return callable(otel_context.get_value(EVAL_EVIDENCE_KEY))


def record_eval_event(name: str, attributes: dict[str, str]) -> None:
    """Keep eval content only in the private process-local recorder."""
    evidence = otel_context.get_value(EVAL_EVIDENCE_KEY)
    if callable(evidence):
        evidence("event", name=name, attributes=attributes)


# Upper bound for ASCII session/conversation identifiers accepted by trace backends.
_SESSION_ID_MAX = 200

# Conversation/session attribute priority at span start. Strands spans set theirs
# after start, so they inherit from the parent. A reflection pass or delegated job
# keys on its own pass/job id so multi-room passes are not forced into one room.
_CONVERSATION_KEYS = (
    "nora.conversation_id",
    "nora.cognition.session_id",
    "nora.pass_id",
    "nora.summons_id",
    "nora.subagent.id",
)

# Inherited from parent span so model-leaf `chat` spans carry their loop, pass kind,
# and retention hint even when the SDK opens them without Nora's attributes.
_INHERITED_KEYS = (
    "nora.trace_kind",
    "nora.loop",
    "nora.pass_kind",
)


def _session_id_for(span: Any, parent_context: Any) -> str | None:
    """Prefer start attributes over inherited IDs and omit invalid identifiers."""
    attrs = getattr(span, "attributes", None) or {}
    for key in _CONVERSATION_KEYS:
        value = attrs.get(key)
        if value is not None:
            return _valid_session_id(str(value))
    parent = trace.get_current_span(parent_context)
    parent_attrs = getattr(parent, "attributes", None) or {}
    inherited = parent_attrs.get("session.id")
    return _valid_session_id(str(inherited)) if inherited is not None else None


def _valid_session_id(value: str) -> str | None:
    if not value or len(value) > _SESSION_ID_MAX or not value.isascii():
        return None
    return value


class TraceIdentityProcessor(SpanProcessor):
    """Stamp conversation identity and inherit loop/kind attributes onto SDK child spans. A
    failure costs the stamp, never the span or the turn."""

    def on_start(self, span: Any, parent_context: Any = None) -> None:
        try:
            session = _session_id_for(span, parent_context)
            if session is not None:
                span.set_attribute("session.id", session)
                span.set_attribute("gen_ai.conversation.id", session)
            attrs = getattr(span, "attributes", None) or {}
            parent = trace.get_current_span(parent_context)
            parent_attrs = getattr(parent, "attributes", None) or {}
            for key in _INHERITED_KEYS:
                if key not in attrs:
                    inherited = parent_attrs.get(key)
                    if inherited is not None:
                        span.set_attribute(key, inherited)
        except Exception:
            log.debug("trace identity not stamped", exc_info=True)



# What a root holds, for the collector. generation: a pass that calls a model. queue: one message's
# way from its bridge to the reply. poll: one round of a loop that calls no model. All are kept; a
# collector short of space thins the polls that ended well.
TraceKind = Literal["generation", "queue", "poll"]

#: The attribute name itself, `nora.` prefixed like every other attribute this
#: module's callers set.
TRACE_KIND = "nora.trace_kind"

_TRACE_KINDS: frozenset[str] = frozenset(get_args(TraceKind))

# Expose the context type here so queue callers need no direct tracing dependency.
TraceCarrier = Context


class _EveryRootIsRecorded(Sampler):
    """Export all roots because the collector decides retention. Children inherit the sampling
    decision so queued turns can rejoin a trace after the root ends. A call out that no work
    made is no root: it is a poll, and polls would drown the store."""

    def should_sample(
        self,
        parent_context: Context | None,
        trace_id: int,
        name: str,
        kind: SpanKind | None = None,
        attributes: Attributes = None,
        links: Sequence[Link] | None = None,
        trace_state: TraceState | None = None,
    ) -> SamplingResult:
        if kind is SpanKind.CLIENT:
            return SamplingResult(Decision.DROP, trace_state=trace_state)
        declared = (attributes or {}).get(TRACE_KIND)
        if declared is not None and declared not in _TRACE_KINDS:
            log.warning(
                "span %s declares trace kind %r, which is not in the vocabulary %s "
                "— exporting it anyway; add it to TraceKind",
                name, declared, sorted(_TRACE_KINDS),
            )
        return SamplingResult(Decision.RECORD_AND_SAMPLE, attributes, trace_state)

    def get_description(self) -> str:
        return "NoraEveryRootIsRecorded"


def build_sampler() -> Sampler:
    """Build the shared production sampling rule, so a test provider exports what production
    does."""
    return ParentBased(root=_EveryRootIsRecorded())




@contextmanager
def span(name: str, **attributes: object) -> Iterator[None]:
    """Set attributes at start because sampling runs then. Record BaseException to include
    cancellation and always re-raise caller errors. Isolate tracer failures so work can continue
    untraced."""
    with _opened_span(name, links=(), parent=None, attributes=attributes):
        yield


@contextmanager
def root_span(name: str, *, links: Sequence[Link] = (),
              parent: Context | None = None,
              **attributes: object) -> Iterator[None]:
    """Start with explicit links. A parent of None selects a true root because ambient context can
    belong to unrelated work."""
    with _opened_span(name, links=links,
                      parent=parent if parent is not None else Context(),
                      attributes=attributes):
        yield


@contextmanager
def poll_span(name: str, **attributes: object) -> Iterator[None]:
    """One round of a loop as a trace of its own, because a call that no root made leaves no span.
    A loop that looks every few seconds opens one only when it found work, and one whose round
    asks a model says `generation` as its kind, so that it is kept as long as those are."""
    with _opened_span(name, links=(), parent=Context(),
                      attributes={TRACE_KIND: "poll", **attributes}):
        yield


@contextmanager
def _opened_span(name: str, *, links: Sequence[Link],
                 parent: Context | None,
                 attributes: dict[str, object]) -> Iterator[None]:
    try:
        cm = trace.get_tracer("nora").start_as_current_span(
            name, context=parent, links=list(links),
            attributes=_safe_attributes(attributes),
        )
        sp = cm.__enter__()
    except Exception:
        # Guard acquisition as well as recording because tracing must not interrupt cleanup in
        # finally.
        log.debug("span %s could not start; running untraced", name, exc_info=True)
        yield
        return
    try:
        try:
            yield
        except BaseException as exc:
            try:
                sp.set_attribute("nora.outcome", type(exc).__name__)
                sp.set_status(Status(StatusCode.ERROR, type(exc).__name__))
                if isinstance(exc, Exception):
                    sp.record_exception(exc)
            except Exception:
                log.debug("span error not recorded for %s", name, exc_info=True)
            raise
    finally:
        try:
            cm.__exit__(None, None, None)
        except Exception:
            # Same reason: a failing exporter on span end must not surface as a
            # tag failure. See the acquisition guard above.
            log.debug("span %s did not close cleanly", name, exc_info=True)


def instrument_aiohttp_app(
    app: object, *, traces: ChoosesTraces | None = None,
    known: Callable[[Any], bool] | None = None,
) -> None:
    """Give each request of `app` one server span around its other middlewares, refused or a stream.
    `traces` chooses which go together where strangers call. With `known`, only a request of a
    caller it knows that names its trace has one. Missing tracing must not prevent startup."""
    # Filtered per app because contrib exclusions are global.
    excluded_paths = frozenset({"/health", "/metrics"})
    try:

        from aiohttp import web
        from opentelemetry.instrumentation.aiohttp_server import (
            AioHttpServerInstrumentor,
            create_aiohttp_middleware,
        )

        # Initialize contrib first because bare middleware lacks required state.
        instrumentor = AioHttpServerInstrumentor()
        if not instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.instrument(
                tracer_provider=trace.get_tracer_provider())
            # Restore Application after initialization to avoid duplicating middleware on later apps
            # and tracing excluded routes.
            instrumentor.uninstrument()
        otel_middleware = create_aiohttp_middleware(
            tracer_provider=trace.get_tracer_provider())

        @web.middleware
        async def _nora_middleware(
            request: web.Request,
            handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
        ):
            if request.path in excluded_paths or (known is not None and not (
                    "traceparent" in request.headers and known(request))):
                return await handler(request)
            try:
                told = request_as_told(request)
                if traces is not None:
                    told[CHOSEN] = traces.trace_for(request)
            except Exception:
                log.debug("request not traced", exc_info=True)
                return await handler(request)

            async def _traced(_told: web.Request) -> web.StreamResponse:
                response = await handler(request)
                if traces is not None:
                    traces.answered(request, response.status)
                return response

            return await otel_middleware(told, _traced)

        app.middlewares.insert(0, _nora_middleware)  # type: ignore[attr-defined]
    except Exception:
        log.debug("aiohttp server tracing not installed", exc_info=True)


def _safe_attributes(attributes: dict[str, object]) -> dict[str, str | bool | int | float]:
    """Coerce independently so one invalid attribute cannot discard other keys."""
    out: dict[str, str | bool | int | float] = {}
    for key, value in attributes.items():
        try:
            out[key] = value if isinstance(value, (str, bool, int, float)) else str(value)
        except Exception:  # a broken attribute must not break a turn
            log.debug("span attribute %s not recorded", key, exc_info=True)
    return out


def annotate(**attributes: object) -> None:
    """Attach facts learned after span creation without propagating telemetry errors. A no-op on
    an ended span, so annotate the per-turn span, never a queued tag's closed dispatch root."""
    try:
        sp = trace.get_current_span()
        for key, value in attributes.items():
            safe = value if isinstance(value, (str, bool, int, float)) else str(value)
            sp.set_attribute(key, safe)
    except Exception:  # a broken tracer must not break a turn
        log.debug("span annotation not recorded", exc_info=True)


def failed(reason: str, **attributes: object) -> None:
    """Mark the current span as failed where the failure was handled and so raises nothing.
    `reason` is a word of the code, never the text of an error or of a message."""
    try:
        sp = trace.get_current_span()
        sp.set_status(Status(StatusCode.ERROR, reason))
        sp.set_attribute("error.type", reason)
    except Exception:  # a broken tracer must not break a turn
        log.debug("span failure not recorded", exc_info=True)
    annotate(**attributes)


def current_span_ids() -> tuple[str, str]:
    """Return 32- and 16-digit hexadecimal IDs or two empty strings outside a recording span."""
    try:
        context = trace.get_current_span().get_span_context()
        if not context.is_valid:
            return "", ""
        return format(context.trace_id, "032x"), format(context.span_id, "016x")
    except Exception:  # a broken tracer must not break a turn
        log.debug("span ids not read", exc_info=True)
        return "", ""


def current_trace_id() -> str | None:
    """Return the 32-digit hexadecimal trace ID or None when no span is recording, never the
    all-zero id of a non-recording span. Never raises."""
    try:
        context = trace.get_current_span().get_span_context()
        if not context.is_valid:
            return None
        return format(context.trace_id, "032x")
    except Exception:  # a broken tracer must not break a turn
        log.debug("trace id not read", exc_info=True)
        return None


#: `traced_read`'s own generic parameter — whatever the wrapped read returns,
#: unchanged, is what it hands back.
T = TypeVar("T")


def _row_count(value: object) -> int | None:
    """Return None when the result's length cannot establish a row count."""
    if value is None:
        return 0
    try:
        return len(value)  # type: ignore[arg-type]
    except TypeError:
        return None


async def traced_read(
    store: str, method: str, coro: Awaitable[T],
    *, count: Callable[[T], int | None] | None = None,
) -> T:
    """Record duration in milliseconds and a meaningful row count on success. Let read failures
    escape the span for error recording before annotation. `count` replaces the default row count
    for a result it cannot read."""
    started = time.perf_counter()
    with span(f"store.{store}.{method}"):
        result = await coro
        attrs: dict[str, object] = {
            "nora.store.duration_ms": round((time.perf_counter() - started) * 1000, 3),
        }
        rows = count(result) if count is not None else _row_count(result)
        if rows is not None:
            attrs["nora.store.row_count"] = rows
        annotate(**attrs)
        return result


def capture_context() -> Context:
    """Capture the trace context at admission, to attach where the work runs; never raises.

    `asyncio.create_task` copies contextvars, so work spawned in a prior turn's `finally` would
    otherwise nest under that turn's span, implying a causal link that does not exist."""
    try:
        return otel_context.get_current()
    except Exception:
        log.debug("trace context could not be captured", exc_info=True)
        return Context()


@contextmanager
def attached(carrier: Context | None) -> Iterator[None]:
    """None starts a new trace. Retain only private evaluation capture state across detachment so
    ambient baggage stays isolated. Never let tracing block cleanup."""
    token = None
    try:
        selected = carrier if carrier is not None else Context()
        evidence = otel_context.get_value(EVAL_EVIDENCE_KEY)
        if callable(evidence):
            selected = otel_context.set_value(EVAL_EVIDENCE_KEY, evidence, selected)
            selected = baggage.set_baggage("nora.eval.capture", "true", context=selected)
        token = otel_context.attach(selected)
    except Exception:
        log.debug("trace context could not be attached; running as inherited",
                  exc_info=True)
    try:
        yield
    finally:
        if token is not None:
            try:
                otel_context.detach(token)
            except Exception:
                log.debug("trace context could not be detached", exc_info=True)


def resolve_otlp_headers(
    headers_env: str, credentials: dict[str, str] | None = None,
) -> dict[str, str] | None:
    """Resolve OTLP headers through the named environment variable without inline values or
    interpolation. The value is OTEL_EXPORTER_OTLP_HEADERS' comma-separated key=value form; an
    empty name or value sends no auth header, not an error."""
    if not headers_env:
        return None
    values = resolve(Path("secret.toml")) if credentials is None else credentials
    raw = values.get(headers_env, "")
    if not raw:
        return None
    headers = dict(parse_env_headers(raw))
    if len(headers) < len([part for part in raw.split(",") if part.strip()]):
        log.warning("a header for the trace collector is left out: its value is not URL-encoded")
    return headers


def trace_attributes(ctx, doctrine) -> dict:
    """Record provenance and counts only. Never include message or note content."""
    message = ctx.message
    return {
        "tag_id": ctx.tag_id,
        # A direct room's address names its person: a `dm` turn's trace carries no room.
        **({} if message.conversation_type == "dm"
           else {"conversation_id": message.conversation_id}),
        "doctrine_sha256": doctrine.sha256,
        "note_index_entries": len(ctx.notes),
    }
