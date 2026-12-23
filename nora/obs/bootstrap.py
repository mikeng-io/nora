"""Start tracing in one process: the provider, its exporter, the propagator and the stock
instrumentors. Only a composition root calls this. An area opens a span only for what no
library can tell."""

from __future__ import annotations

import sys
from typing import Literal

from opentelemetry import propagate, trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.aiohttp_client import AioHttpClientInstrumentor
from opentelemetry.instrumentation.asyncpg import AsyncPGInstrumentor
from opentelemetry.instrumentation.redis import RedisInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter, SpanExporter

from .errors import otel_span_processor
from .library_spans import (
    OwnServicesPropagator,
    ValueFreeExporter,
    note_destination,
    route_of,
)
from .tracing import TraceIdentityProcessor, build_sampler, resolve_otlp_headers


def span_exporter(
    kind: Literal["console", "file", "otlp_http"], endpoint: str, *,
    headers_env: str = "", credentials: dict[str, str] | None = None,
) -> SpanExporter:
    """Build the exporter the settings name; an unknown one is refused."""
    if kind == "otlp_http":
        return OTLPSpanExporter(
            endpoint=endpoint, headers=resolve_otlp_headers(headers_env, credentials))
    if kind == "file":
        return ConsoleSpanExporter(out=open(endpoint, "a", encoding="utf-8"))
    if kind == "console":
        return ConsoleSpanExporter(out=sys.stdout)
    raise ValueError(f"unknown tracing exporter: {kind!r}")


def start_tracing(
    exporter: SpanExporter, *, service_name: str,
    service_version: str = "", environment: str = "",
) -> None:
    """Trace this process and every Postgres, Redis and aiohttp call it makes. An empty version
    or environment is left off, because it means unknown."""
    named = {"service.name": service_name, "service.version": service_version,
             "deployment.environment": environment}
    provider = TracerProvider(
        resource=Resource.create({key: value for key, value in named.items() if value}),
        sampler=build_sampler())
    provider.add_span_processor(TraceIdentityProcessor())
    # An error report then carries the ids of the trace it happened in.
    if (sentry := otel_span_processor()) is not None:
        provider.add_span_processor(sentry)
    provider.add_span_processor(BatchSpanProcessor(ValueFreeExporter(exporter)))
    trace.set_tracer_provider(provider)
    # Baggage holds the private evaluation mark, so only the trace context crosses a process.
    propagate.set_global_textmap(OwnServicesPropagator())
    # SQLAlchemy's own instrumentor refuses SQLAlchemy 2.1, so Postgres is traced at its driver.
    # A library version an instrumentor refuses raises, because it would else be left untraced.
    AsyncPGInstrumentor().instrument(tracer_provider=provider, raise_exception_on_conflict=True)
    RedisInstrumentor().instrument(tracer_provider=provider, raise_exception_on_conflict=True)
    AioHttpClientInstrumentor().instrument(
        tracer_provider=provider, raise_exception_on_conflict=True,
        url_filter=route_of, request_hook=note_destination)
