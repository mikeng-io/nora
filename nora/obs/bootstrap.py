"""Start tracing in one process: the propagator, the provider, its exporter and the stock
instrumentors. Only a composition root calls this. An area opens a span only for what no
library can tell."""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Protocol

from opentelemetry import propagate, trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.aiohttp_client import AioHttpClientInstrumentor
from opentelemetry.instrumentation.asyncpg import AsyncPGInstrumentor
from opentelemetry.instrumentation.httpx import (
    HTTPX2ClientInstrumentor,
    HTTPXClientInstrumentor,
)
from opentelemetry.instrumentation.redis import RedisInstrumentor
from opentelemetry.instrumentation.urllib import URLLibInstrumentor
from opentelemetry.instrumentation.urllib3 import URLLib3Instrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter, SpanExporter

from nora.infra.aws import signed_session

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
    @property
    def aws_log_group(self) -> str: ...


class _FrozenBetweenAnswers(TracerProvider):
    """For a process that AWS stops once it has answered: what waits leaves before the answer."""

    _sending = ThreadPoolExecutor(1, thread_name_prefix="spans-leave")

    async def leave(self) -> None:
        # `force_flush` keeps to no time of its own, so the wait ends and the thread goes on.
        sent = asyncio.get_running_loop().run_in_executor(self._sending, self.force_flush)
        await asyncio.wait({sent}, timeout=_EXPORT_SECONDS)


async def spans_leave(_request: object, _response: object) -> None:
    """An app's `on_response_prepare`, which runs once the request's own span has ended."""
    provider = trace.get_tracer_provider()
    if isinstance(provider, _FrozenBetweenAnswers):
        await provider.leave()


@dataclass(frozen=True)
class _FromEnvironment:
    """The settings of a process that reads no `config.toml`."""

    enabled: bool
    exporter: str
    endpoint: str
    headers_env: str
    aws_log_group: str = ""


def start_tracing_from_environment(env: Mapping[str, str], *, service_name: str) -> None:
    """Start tracing in a process that has its settings from its environment, in
    `NORA_TRACING_ENABLED`, `_EXPORTER`, `_ENDPOINT` and `_HEADERS_ENV`."""
    start_tracing(
        _FromEnvironment(
            enabled=env.get("NORA_TRACING_ENABLED", "").lower() in ("1", "true", "yes", "on"),
            exporter=env.get("NORA_TRACING_EXPORTER", "otlp_http"),
            endpoint=env.get("NORA_TRACING_ENDPOINT", ""),
            headers_env=env.get("NORA_TRACING_HEADERS_ENV", "")),
        service_name=service_name, service_version=env.get("OTEL_SERVICE_VERSION", ""),
        environment="", credentials=env)


def span_exporter(
    settings: TracingSettings, credentials: Mapping[str, str], *, timeout: float | None = None,
    log_stream: str = "",
) -> SpanExporter:
    """Build the exporter the settings name; an unknown one is refused."""
    if settings.aws_log_group:
        region = settings.endpoint.split(".")[1]  # the settings take no other form of address
        return OTLPSpanExporter(
            endpoint=settings.endpoint, timeout=timeout, session=signed_session(region, "xray"),
            headers={"x-aws-log-group": settings.aws_log_group, "x-aws-log-stream": log_stream})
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
    on_aws = bool(settings.aws_log_group)
    try:
        exporter = ValueFreeExporter(
            span_exporter(settings, credentials, log_stream=service_name,
                          timeout=_EXPORT_SECONDS if strangers_call or on_aws else None),
            # The model calls' spans quote the room, which is for the operator's own collector only.
            strangers_call=strangers_call or on_aws)
        # An empty version or environment is left off, because it means unknown.
        named = {"service.name": service_name, "service.version": service_version,
                 "deployment.environment": environment}
        provider = (_FrozenBetweenAnswers if on_aws else TracerProvider)(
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


def end_tracing(*, within: float = 1.0) -> None:
    """Send the spans that wait, for so many seconds at most. Without it the SDK holds the end of
    the process for up to 30 s while the collector is away."""
    provider = trace.get_tracer_provider()
    if isinstance(provider, TracerProvider):
        sending = threading.Thread(target=provider.shutdown, daemon=True)
        sending.start()
        sending.join(within)


def _instrument_the_libraries(provider: TracerProvider) -> None:
    """Raise when a library's version is refused: it would else be left untraced in silence."""
    # SQLAlchemy's own instrumentor refuses SQLAlchemy 2.1, so Postgres is traced at its driver.
    AsyncPGInstrumentor().instrument(tracer_provider=provider, raise_exception_on_conflict=True)
    RedisInstrumentor().instrument(tracer_provider=provider, raise_exception_on_conflict=True)
    # Only aiohttp marks a call as going to Nora's own service, so these send no trace context.
    for other in (HTTPXClientInstrumentor, HTTPX2ClientInstrumentor, URLLibInstrumentor,
                  URLLib3Instrumentor):
        other().instrument(tracer_provider=provider, raise_exception_on_conflict=True)
    AioHttpClientInstrumentor().instrument(
        tracer_provider=provider, raise_exception_on_conflict=True,
        url_filter=route_of, request_hook=note_destination)
