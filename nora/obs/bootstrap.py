"""Install and shut down the process's OpenTelemetry SDK."""

from __future__ import annotations

import logging
import os
import re
import signal
from collections.abc import Iterable, Iterator
from contextlib import ExitStack, contextmanager
from threading import current_thread, main_thread
from urllib.parse import urljoin, urlsplit

from aiohttp import TraceConfig, TraceRequestRedirectParams
from opentelemetry import metrics, propagate, trace
from opentelemetry._logs import set_logger_provider
from opentelemetry.exporter.otlp.proto.grpc._log_exporter import OTLPLogExporter as GrpcLogs
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter as GrpcMetrics
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter as GrpcSpans
from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter as HttpLogs
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter as HttpMetrics
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter as HttpSpans
from opentelemetry.instrumentation.aiohttp_client import AioHttpClientInstrumentor
from opentelemetry.instrumentation.aiohttp_server import AioHttpServerInstrumentor
from opentelemetry.instrumentation.asyncpg import AsyncPGInstrumentor
from opentelemetry.instrumentation.botocore import BotocoreInstrumentor
from opentelemetry.instrumentation.logging import LoggingInstrumentor
from opentelemetry.instrumentation.redis import RedisInstrumentor
from opentelemetry.instrumentation.requests import RequestsInstrumentor
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
from opentelemetry.instrumentation.system_metrics import SystemMetricsInstrumentor
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from requests import PreparedRequest, Response

from .logging import scrub_root_handlers

log = logging.getLogger(__name__)


def _resource(service_name: str, host_release: str) -> Resource:
    detected = Resource.create()
    attrs = dict(detected.attributes)
    effective_name = attrs.get("service.name", "")
    if not isinstance(effective_name, str) or not effective_name or effective_name.startswith(
        "unknown_service"
    ):
        attrs["service.name"] = service_name
    attrs.setdefault("service.namespace", "nora")
    if not attrs.get("service.version"):
        attrs.pop("service.version", None)
        if host_release:
            attrs["service.version"] = host_release
    return Resource(attrs, detected.schema_url)


def _uses_grpc(signal: str) -> bool:
    protocol = os.environ.get(
        f"OTEL_EXPORTER_OTLP_{signal}_PROTOCOL",
        os.environ.get("OTEL_EXPORTER_OTLP_PROTOCOL", "http/protobuf"),
    )
    if protocol not in {"grpc", "http/protobuf"}:
        raise ValueError(f"unsupported OTLP {signal.lower()} protocol")
    return protocol == "grpc"


def _hosts(urls: Iterable[str]) -> frozenset[str]:
    return frozenset(
        parsed.hostname
        for url in urls
        if (parsed := urlsplit(url)).scheme in {"http", "https"} and parsed.hostname
    )


@contextmanager
def _excluded_urls(variable: str, *patterns: str) -> Iterator[None]:
    original = os.environ.get(variable)
    os.environ[variable] = ",".join(filter(None, [original, *patterns]))
    try:
        yield
    finally:
        if original is None:
            os.environ.pop(variable, None)
        else:
            os.environ[variable] = original


def _instrument_http(internal_urls: Iterable[str], shutdown: ExitStack) -> None:
    hosts = _hosts(internal_urls)
    authorities = "|".join(
        re.escape(f"[{host}]" if ":" in host else host) for host in sorted(hosts)
    )
    external = rf"(?i:^https?://(?!(?:{authorities})(?::[0-9]+)?(?:[/#?]|$)))" if hosts else "."
    fields = propagate.get_global_textmap().fields

    def strip_redirect(headers, origin: str, target: str | None) -> None:
        if target:
            try:
                if urlsplit(urljoin(origin, target)).hostname in hosts:
                    return
            except ValueError:
                pass
            for field in fields:
                headers.pop(field, None)

    async def aio_redirect(_session, _ctx, params: TraceRequestRedirectParams) -> None:
        strip_redirect(
            params.headers, str(params.url),
            params.response.headers.get("Location") or params.response.headers.get("URI"),
        )

    def requests_redirect(response: Response, **_kwargs) -> None:
        strip_redirect(response.request.headers, response.url, response.headers.get("Location"))

    def requests_hook(_span: trace.Span, request: PreparedRequest) -> None:
        request.register_hook("response", requests_redirect)

    redirects = TraceConfig()
    redirects.on_request_redirect.append(aio_redirect)
    # aiohttp reads the exclusion when it creates each client session.
    shutdown.enter_context(_excluded_urls("OTEL_PYTHON_AIOHTTP_CLIENT_EXCLUDED_URLS", external))
    AioHttpClientInstrumentor().instrument(trace_configs=[redirects])
    requests_excluded = os.environ.get("OTEL_PYTHON_REQUESTS_EXCLUDED_URLS", "")
    RequestsInstrumentor().instrument(
        excluded_urls=",".join(filter(None, [requests_excluded, external])),
        request_hook=requests_hook,
    )
    with _excluded_urls("OTEL_PYTHON_AIOHTTP_SERVER_EXCLUDED_URLS", "^/health$"):
        AioHttpServerInstrumentor().instrument()


def _exit_on_sigterm(signum: int, _frame) -> None:
    raise SystemExit(128 + signum)


@contextmanager
def bootstrap(
    service_name: str,
    *,
    internal_urls: Iterable[str] = (),
    secrets: Iterable[str] = (),
    host_release: str = "",
) -> Iterator[None]:
    """Own the SDK for one composition root."""
    if os.environ.get("OTEL_SDK_DISABLED", "").strip().lower() == "true":
        yield
        return

    with ExitStack() as shutdown:
        if current_thread() is main_thread() and signal.getsignal(signal.SIGTERM) == signal.SIG_DFL:
            signal.signal(signal.SIGTERM, _exit_on_sigterm)
            shutdown.callback(signal.signal, signal.SIGTERM, signal.SIG_DFL)
        try:
            resource = _resource(service_name, host_release)
            spans = TracerProvider(resource=resource, shutdown_on_exit=False)
            shutdown.callback(spans.shutdown)
            spans.add_span_processor(BatchSpanProcessor(
                GrpcSpans() if _uses_grpc("TRACES") else HttpSpans()
            ))
            meters = MeterProvider(resource=resource, shutdown_on_exit=False, metric_readers=[
                PeriodicExportingMetricReader(
                    GrpcMetrics() if _uses_grpc("METRICS") else HttpMetrics()
                ),
            ])
            shutdown.callback(meters.shutdown)
            logs = LoggerProvider(resource=resource, shutdown_on_exit=False)
            shutdown.callback(logs.shutdown)
            logs.add_log_record_processor(BatchLogRecordProcessor(
                GrpcLogs() if _uses_grpc("LOGS") else HttpLogs()
            ))
            trace.set_tracer_provider(spans)
            metrics.set_meter_provider(meters)
            set_logger_provider(logs)
            LoggingInstrumentor().instrument()
            scrub_root_handlers(secrets)
            _instrument_http(internal_urls, shutdown)
            SQLAlchemyInstrumentor().instrument()
            AsyncPGInstrumentor().instrument()
            RedisInstrumentor().instrument()
            BotocoreInstrumentor().instrument()
            SystemMetricsInstrumentor().instrument()
        except Exception:
            log.warning("OpenTelemetry setup failed", exc_info=True)
        yield
