"""Start tracing in one process: the propagator, the provider, its exporter and the stock
instrumentors. Only a composition root calls this. An area opens a span only for what no
library can tell."""

from __future__ import annotations

import logging
import sys
from collections.abc import Mapping
from typing import Protocol

from opentelemetry import propagate, trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.aiohttp_client import AioHttpClientInstrumentor
from opentelemetry.instrumentation.asyncpg import AsyncPGInstrumentor
from opentelemetry.instrumentation.redis import RedisInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter, SpanExporter

from .errors import otel_span_processor
from .span_content import ValueFreeExporter, route_of
from .trace_context import NoraPropagator, note_destination
from .tracing import TraceIdentityProcessor, build_sampler, resolve_otlp_headers

log = logging.getLogger("nora.tracing")

#: For a process strangers call: how long one export may take, in seconds, and how many spans wait.
#: With the collector away, a stop then waits for at most three exports, never the SDK's 30 s.
_EXPORT_SECONDS = 2.0
_SPANS_WAITING = 1024


class TracingSettings(Protocol):
    """What `[obs.tracing]` says."""

    @property
    def enabled(self) -> bool: ...
    @property
    def exporter(self) -> str: ...
    @property
    def endpoint(self) -> str: ...
    @property
    def headers_env(self) -> str: ...


def span_exporter(
    settings: TracingSettings, credentials: Mapping[str, str], *, timeout: float | None = None,
) -> SpanExporter:
    """Build the exporter the settings name; an unknown one is refused."""
    if settings.exporter == "otlp_http":
        return OTLPSpanExporter(
            endpoint=settings.endpoint, timeout=timeout,
            headers=resolve_otlp_headers(settings.headers_env, dict(credentials)))
    if settings.exporter == "file":
        return ConsoleSpanExporter(out=open(settings.endpoint, "a", encoding="utf-8"))
    if settings.exporter == "console":
        return ConsoleSpanExporter(out=sys.stdout)
    raise ValueError(f"unknown tracing exporter: {settings.exporter!r}")


def start_tracing(
    settings: TracingSettings, *, service_name: str, service_version: str, environment: str,
    credentials: Mapping[str, str], strangers_call: bool = False,
) -> None:
    """Trace this process and every Postgres, Redis and aiohttp call it makes, if the settings say
    so. `strangers_call` is for a process anyone may call. A fault costs the traces, never the
    process."""
    # First, and with tracing off too: an answer can name the trace its request is in.
    propagate.set_global_textmap(NoraPropagator(strangers_call=strangers_call))
    if not settings.enabled:
        return
    try:
        exporter = ValueFreeExporter(
            span_exporter(settings, credentials,
                          timeout=_EXPORT_SECONDS if strangers_call else None),
            strangers_call=strangers_call)
        # An empty version or environment is left off, because it means unknown.
        named = {"service.name": service_name, "service.version": service_version,
                 "deployment.environment": environment}
        provider = TracerProvider(
            resource=Resource.create({key: value for key, value in named.items() if value}),
            sampler=build_sampler())
        provider.add_span_processor(TraceIdentityProcessor())
        # An error report then carries the ids of the trace it happened in.
        if (sentry := otel_span_processor()) is not None:
            provider.add_span_processor(sentry)
        provider.add_span_processor(BatchSpanProcessor(
            exporter, max_queue_size=_SPANS_WAITING if strangers_call else None))
        trace.set_tracer_provider(provider)
        _instrument_the_libraries(provider)
    except Exception as exc:  # noqa: BLE001 — its own words may hold the address
        log.warning("tracing setup failed; some or all spans are missing (%s)", type(exc).__name__)


def _instrument_the_libraries(provider: TracerProvider) -> None:
    """Raise when a library's version is refused: it would else be left untraced in silence."""
    # SQLAlchemy's own instrumentor refuses SQLAlchemy 2.1, so Postgres is traced at its driver.
    AsyncPGInstrumentor().instrument(tracer_provider=provider, raise_exception_on_conflict=True)
    RedisInstrumentor().instrument(tracer_provider=provider, raise_exception_on_conflict=True)
    AioHttpClientInstrumentor().instrument(
        tracer_provider=provider, raise_exception_on_conflict=True,
        url_filter=route_of, request_hook=note_destination)
