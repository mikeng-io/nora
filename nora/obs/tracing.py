"""OTel plumbing: the sampler, the generic named-span helper, and context propagation — everything
here
is pure OpenTelemetry with no `strands` import, which is the point
(`tests/test_boundaries.py::test_strands_import_boundary` allows `strands` only under
`nora/agent/`).
Provider/exporter setup lives in `nora.agent.telemetry.setup_agent_tracing`, called from
`nora/__main__.py` (the composition root) with `build_sampler()` passed in as a plain value; see the
comment above `span` for why this module cannot make that call itself."""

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
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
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

log = logging.getLogger("nora.tracing")

# Private, process-local context; never propagated as network baggage.
EVAL_EVIDENCE_KEY = "nora.eval.evidence"


def eval_capture_enabled() -> bool:
    return callable(otel_context.get_value(EVAL_EVIDENCE_KEY))


def record_eval_event(name: str, attributes: dict[str, str]) -> None:
    """Keep eval content only in the private process-local recorder."""
    evidence = otel_context.get_value(EVAL_EVIDENCE_KEY)
    if callable(evidence):
        evidence("event", name=name, attributes=attributes)


#: Langfuse drops a session id longer than this, or with a non-ASCII character,
#: silently (langfuse.com/docs/observability/features/sessions).
_SESSION_ID_MAX = 200

#: The attribute a span carries its room under, WHEN IT IS STARTED WITH IT:
#: the roots and stages that pass it to `nora.obs.tracing.span`. Strands spans
#: never start with it: Strands opens a span and sets `trace_attributes` after,
#: past `on_start`, so they take their session from the parent instead (see the
#: installed `strands/telemetry/tracer.py`).
#: A Cognition session has no room either: `nora.cognition.session_id` is its
#: own natural identity (one session's agent calls group as one conversation —
#: a multi-room background session is not forced into one room).
_CONVERSATION_KEYS = (
    "nora.conversation_id",
    "nora.cognition.session_id",
)

#: First match wins. Langfuse's recognised `langfuse.observation.type` values;
#: a span not in the table is left to Langfuse, which types the model calls,
#: agents and tools from their GenAI attributes. What goes here is the plumbing
#: UNDER a model call that R-76 keeps on purpose, so an operator can filter a
#: trace to the LLM work without reading span names.
_OBSERVATION_TYPES: tuple[tuple[str, str], ...] = (
    ("engagement.admission", "guardrail"),
    ("store.", "retriever"),
    ("engagement.", "chain"),
    ("agent.prefill", "chain"),
    ("execute_event_loop_cycle", "chain"),
)


def _session_id_for(span: Any, parent_context: Any) -> str | None:
    """The room a span belongs to: its own start attribute, else its parent's stamp.
    A session id is valid when Langfuse will keep it."""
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
    """Stamp every span with its conversation and its observation type.
    **One seam, not a stamp at each call site.** Engagement roots carry `nora.conversation_id`, but
    Langfuse groups sessions only by `session.id`."""

    def on_start(self, span: Any, parent_context: Any = None) -> None:
        try:
            session = _session_id_for(span, parent_context)
            if session is not None:
                span.set_attribute("session.id", session)
                span.set_attribute("gen_ai.conversation.id", session)
            attrs = getattr(span, "attributes", None) or {}
            # `nora.trace_kind` inherited from the parent: the collector's tail policy drops a
            # whole trace only when a span carries `plumbing`, and a span missing the key reads
            # as non-plumbing.
            # The root declares it at start; children never set it themselves, so a plumbing
            # trace whose root arrives late (ends after the tail window) would otherwise read as
            # undeclared and be kept.
            if "nora.trace_kind" not in attrs:
                parent = trace.get_current_span(parent_context)
                inherited = (getattr(parent, "attributes", None) or {}).get(
                    "nora.trace_kind")
                if inherited is not None:
                    span.set_attribute("nora.trace_kind", inherited)
            if "langfuse.observation.type" not in attrs:
                name = getattr(span, "name", "") or ""
                for prefix, kind in _OBSERVATION_TYPES:
                    if name.startswith(prefix):
                        span.set_attribute("langfuse.observation.type", kind)
                        break
        except Exception:
            log.debug("trace identity not stamped", exc_info=True)



#: The attribute a ROOT span uses to say what kind of work is under it. A
#: CLOSED set as a `Literal` so the vocabulary is DERIVED from the code rather
#: than hand-copied into the collector's retention policy.
#:
#: Since the SigNoz cutover (ADR 0034) this is a RETENTION HINT that travels
#: with the span, not an SDK drop: the collector's tail policy reads it after
#: the outcome is known. A head sampler deciding at span START could never
#: keep "a plumbing root that later failed" — the failure does not exist yet.
#:
#: * `generation` — a model call can happen under this root. Always retained.
#: * `plumbing` — deterministic stage sequencing with no model call anywhere
#:   under it. The collector drops it when the run ends well and keeps it on
#:   error; its routine signal belongs on a counter either way.
#: * `queue` — a bounded bridge operation linked to its producer/previous
#:   attempt. Retained by the collector; never a model call or message body.
TraceKind = Literal["generation", "plumbing", "queue"]

#: The attribute name itself, `nora.` prefixed like every other attribute this
#: module's callers set.
TRACE_KIND = "nora.trace_kind"

_TRACE_KINDS: frozenset[str] = frozenset(get_args(TraceKind))

#: What `capture_context` hands back and `attached` takes. Aliased so a
#: pipeline that carries one across a queue names THIS module rather than
#: `opentelemetry`: a stage should not import a tracing vendor to hold an
#: opaque handle it never inspects.
TraceCarrier = Context


class _EveryRootIsRecorded(Sampler):
    """THE ROOT DECISION (R-76, amended for SigNoz): **every root is recorded and exported** —
    retention is
    the collector's job, taken with the outcome in hand.
    Before ADR 0034 the sampler dropped `plumbing` roots outright, because the only destinations
    were Langfuse (an LLM-observability tool) and a Jaeger that could not use them."""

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
    """The sampler `setup_tracing` installs, exposed so a TEST provider can be built with the SAME
    rule
    production runs.
    `tests/conftest.py`'s `exported_spans` fixture uses this; without it a test provider would
    export spans production drops, and assertions about «what reaches the collector» would measure a
    provider no deployment has."""
    return ParentBased(root=_EveryRootIsRecorded())


#: Provider setup is not here: `nora.agent` sits ABOVE `nora.obs` in the
#: layered-import contract (`pyproject.toml`, "layered architecture"), so this
#: module importing from `nora.agent`, even lazily inside a function, would be
#: the violation `uv run lint-imports` refuses. `nora/__main__.py` (the
#: composition root, outside the layer graph) calls
#: `nora.agent.telemetry.setup_agent_tracing` and passes it `build_sampler()`
#: as a plain value.


@contextmanager
def span(name: str, **attributes: object) -> Iterator[None]:
    """One named span, and **never load-bearing** — the same rule
    `nora.agent.telemetry.setup_agent_tracing` keeps at provider setup.
    Spans opened here (one per turn, children named for the stages) make a turn that fails BEFORE
    the model call end **visibly, at a named stage** instead of producing no trace."""
    with _opened_span(name, links=(), parent=None, attributes=attributes):
        yield


@contextmanager
def root_span(name: str, *, links: Sequence[Link] = (),
              parent: Context | None = None,
              **attributes: object) -> Iterator[None]:
    """A fresh trace root — the same guards as `span`, with the parent and links a root needs
    spelled out
    because ambient context is WRONG here.
    The queue/generation seam is why this exists: a `queue.attempt` or the `engagement` generation
    root must NOT inherit whichever span happens to be current in the consumer's task (a claim span
    parenting a model trace is exactly the nesting docs/design/platform/README.md forbids)."""
    with _opened_span(name, links=links,
                      parent=parent if parent is not None else Context(),
                      attributes=attributes):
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
        # ACQUISITION is guarded too, not just recording: a span can be opened inside a
        # `finally` after the tag pipeline's outer `except BaseException` has run, where
        # anything raised escapes `run()` and takes out the whole tag rather than just the
        # trace.
        # The untraced body still runs.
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


def instrument_aiohttp_app(app: object) -> None:
    """Attach the contrib aiohttp-server middleware to a `web.Application`, skipping the routes
    that are
    only ever polled.
    `/health` and `/metrics` are scraped on a timer — their spans are the same "97% plumbing" noise
    R-76 was registered for, except here they can never fail interestingly either (a dead endpoint
    produces no span to keep)."""
    excluded_paths = frozenset({"/health", "/metrics"})
    try:

        from aiohttp import web
        from opentelemetry.instrumentation.aiohttp_server import (
            AioHttpServerInstrumentor,
            create_aiohttp_middleware,
        )

        instrumentor = AioHttpServerInstrumentor()
        if not instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.instrument(
                tracer_provider=trace.get_tracer_provider())
            # Initialize contrib's state, then restore Application: this app already exists and
            # gets its middleware below.
            # Leaving the global constructor patched would also instrument every subsequent app,
            # duplicating this middleware and tracing excluded poll routes.
            instrumentor.uninstrument()
        otel_middleware = create_aiohttp_middleware(
            tracer_provider=trace.get_tracer_provider())

        @web.middleware
        async def _nora_middleware(
            request: web.Request,
            handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
        ):
            if request.path in excluded_paths:
                return await handler(request)
            return await otel_middleware(request, handler)

        app.middlewares.append(_nora_middleware)  # type: ignore[attr-defined]
    except Exception:
        log.debug("aiohttp server tracing not installed", exc_info=True)


def _safe_attributes(attributes: dict[str, object]) -> dict[str, str | bool | int | float]:
    """Coerce to what OTel accepts, PER KEY, and never raise.
    Per key rather than in one `try`, so a value that cannot be rendered costs only itself, not the
    attributes after it."""
    out: dict[str, str | bool | int | float] = {}
    for key, value in attributes.items():
        try:
            out[key] = value if isinstance(value, (str, bool, int, float)) else str(value)
        except Exception:  # a broken attribute must not break a turn
            log.debug("span attribute %s not recorded", key, exc_info=True)
    return out


def annotate(**attributes: object) -> None:
    """Add attributes to the span that is CURRENT right now, and never raise.
    `span` takes its attributes at entry; this is for anything a stage only learns on the way out —
    an outcome, a stop reason, a latency."""
    try:
        sp = trace.get_current_span()
        for key, value in attributes.items():
            safe = value if isinstance(value, (str, bool, int, float)) else str(value)
            sp.set_attribute(key, safe)
    except Exception:  # a broken tracer must not break a turn
        log.debug("span annotation not recorded", exc_info=True)


def current_span_ids() -> tuple[str, str]:
    """The CURRENT span's `(trace_id, span_id)` as 32 and 16 hex characters, or `("", "")` when
    there is no
    recording span.
    Never raises."""
    try:
        context = trace.get_current_span().get_span_context()
        if not context.is_valid:
            return "", ""
        return format(context.trace_id, "032x"), format(context.span_id, "016x")
    except Exception:  # a broken tracer must not break a turn
        log.debug("span ids not read", exc_info=True)
        return "", ""


def current_trace_id() -> str | None:
    """The CURRENT span's trace id as 32 hex characters, or `None` when there is no recording span
    (tracing
    off, or called outside one).
    Never raises."""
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
    """`len(value)` when that means something as a row count, else `None` — never a guessed number.
    `None` means the attribute is left off the span (`traced_read` only sets it when this returns a
    number)."""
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
    """Await `coro` — ONE store read — under `store.<store>.<method>`, with
    `nora.store.duration_ms` and
    (where the result is sized) `nora.store.row_count` recorded on success.
    `count`, when given, replaces `_row_count` as how the row count is derived from the result, for
    a result `_row_count` cannot read."""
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
    """The current trace context, to be re-`attached` on whatever task picks the work up later.
    Never raises; an empty `Context` is the degraded answer."""
    try:
        return otel_context.get_current()
    except Exception:
        log.debug("trace context could not be captured", exc_info=True)
        return Context()


@contextmanager
def attached(carrier: Context | None) -> Iterator[None]:
    """Replace trace parenting while retaining local evaluation custody.
    Only the private recorder and its capture marker follow the owned work; other ambient
    trace/baggage stays detached."""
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
    """`headers_env` names an environment variable (DEC-8: `*_env`, never the value inlined, no
    `${VAR}`
    interpolation); its content is OTel's own `OTEL_EXPORTER_OTLP_HEADERS` shape — comma-separated
    `key=value` pairs, URL-encoded.
    Public (not `_resolve_headers`) because `nora.agent.telemetry` — the only module allowed to
    build the actual `OTLPSpanExporter` — needs this exact logic, and `nora.agent` importing this
    pure, strands-free function from `nora.obs` is the direction the layered contract allows."""
    if not headers_env:
        return None
    values = resolve(Path("secret.toml")) if credentials is None else credentials
    raw = values.get(headers_env, "")
    if not raw:
        return None
    return dict(parse_env_headers(raw))


def trace_attributes(ctx, doctrine) -> dict:
    """Provenance only — never message content (see the dedicated test for this).
    It is the one fact a turn with NO notes cannot otherwise report in its trace."""
    return {
        "tag_id": ctx.tag_id,
        "conversation_id": ctx.message.conversation_id,
        "doctrine_sha256": doctrine.sha256,
        "note_index_entries": len(ctx.notes),
    }


def setup_process_tracing(
    *, sampler: Sampler, service_name: str, exporter: str, endpoint: str,
    headers_env: str, credentials: dict[str, str] | None = None,
    service_version: str = "", environment: str = "",
) -> None:
    """Provider/exporter setup for a process with no Strands spans — `presence` and `analytics`,
    which the
    layered contract keeps OFF `nora.agent` (and so off `setup_agent_tracing` and
    `StrandsTelemetry`).
    Same shape as the agent path minus the Strands exporter helpers: Nora's R-76 sampler on the
    provider, `TraceIdentityProcessor` for the session / `nora.trace_kind` / observation-type
    stamps, plain OTel exporters, then `trace.set_tracer_provider` LAST — the registration, not the
    build, is what makes the no-op `ProxyTracerProvider` global real."""
    if exporter not in ("console", "file", "otlp_http"):
        raise ValueError(f"unknown tracing exporter: {exporter!r}")
    from opentelemetry.sdk.trace.export import (
        BatchSpanProcessor,
        ConsoleSpanExporter,
    )
    resource_attrs: dict[str, str] = {"service.name": service_name}
    if service_version:
        resource_attrs["service.version"] = service_version
    if environment:
        resource_attrs["deployment.environment"] = environment
    provider = TracerProvider(
        resource=Resource.create(resource_attrs), sampler=sampler)
    provider.add_span_processor(TraceIdentityProcessor())
    # Same bridge as setup_agent_tracing: Sentry events carry THIS provider's
    # trace/span ids. nora.obs sibling, optional dependency, never load-bearing.
    from .errors import otel_span_processor

    _sentry_bridge = otel_span_processor()
    if _sentry_bridge is not None:
        provider.add_span_processor(_sentry_bridge)
    if exporter in ("console", "file"):
        import sys as _sys
        from typing import IO
        from typing import Any as _Any

        out: IO[_Any] = _sys.stdout
        if exporter == "file":
            out = open(endpoint, "a", encoding="utf-8")  # noqa: SIM115
        provider.add_span_processor(
            BatchSpanProcessor(ConsoleSpanExporter(out=out)))
    else:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
            OTLPSpanExporter,
        )
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(
            endpoint=endpoint,
            headers=resolve_otlp_headers(headers_env, credentials))))
    trace.set_tracer_provider(provider)
