"""Exercise process instrumentation with fresh SDK globals in each case."""

import asyncio
import json
import logging
import os
import subprocess
import sys
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest.mock import patch

import pytest
import requests
from aiohttp import ClientSession, web
from opentelemetry import metrics, trace
from opentelemetry._logs import get_logger_provider
from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter


@contextmanager
def collector():
    payloads = {}

    class Collector(BaseHTTPRequestHandler):
        def do_POST(self):
            data = self.rfile.read(int(self.headers["Content-Length"]))
            assert data
            payloads[self.path] = data
            self.send_response(200)
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Collector)
    with server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"] = f"http://127.0.0.1:{server.server_port}"
            yield payloads
        finally:
            server.shutdown()
            thread.join()


def _providers():
    return trace.get_tracer_provider(), metrics.get_meter_provider(), get_logger_provider()


def _test_providers() -> None:
    from nora.obs.bootstrap import bootstrap

    with collector() as paths:
        with bootstrap("generated-nora"):
            before = _providers()
            assert len({type(p) for p in before}) == 3
            with trace.get_tracer(__name__).start_as_current_span("generated"):
                metrics.get_meter(__name__).create_counter("nora.generated.calls").add(1)
                logging.getLogger("generated").warning("generated log")
            assert _providers() == before
        assert set(paths) == {"/v1/traces", "/v1/metrics", "/v1/logs"}


def _test_disabled() -> None:
    from nora.obs.bootstrap import bootstrap

    with collector() as paths:
        before = _providers()
        os.environ["OTEL_SDK_DISABLED"] = "true"
        with bootstrap("generated-nora"):
            assert _providers() == before
            with trace.get_tracer(__name__).start_as_current_span("disabled") as span:
                assert not span.is_recording()
        assert not paths


async def _http_case(allowed: bool, via: str) -> None:
    from nora.config import Config, PlatformsConfig, PresenceConfig, SignalPlatformConfig
    from nora.obs.bootstrap import bootstrap

    cfg = Config.model_construct(
        platforms=PlatformsConfig(signal=SignalPlatformConfig(
            base_url="http://generated-signal", account="generated", enabled=False,
        )),
        presence=PresenceConfig(refresh_url="http://127.0.0.1"),
    )
    request_headers = []
    with collector(), bootstrap("generated-nora", internal_urls=cfg.internal_http_urls()):
        async def receiver(request):
            request_headers.append(request.headers.get("traceparent"))
            return web.Response(text="arrived")

        async def redirect(_request):
            raise web.HTTPTemporaryRedirect(f"http://localhost:{port}/receive")

        app = web.Application()
        app.router.add_get("/receive", receiver)
        app.router.add_get("/redirect", redirect)
        runner = web.AppRunner(app)
        await runner.setup()
        try:
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            (port,) = [socket.getsockname()[1] for socket in site._server.sockets]
            host = "127.0.0.1" if allowed else "localhost"
            url = f"http://{host}:{port}/receive"
            with trace.get_tracer(__name__).start_as_current_span("generated") as span:
                trace_id = f"{span.get_span_context().trace_id:032x}"

                async def get(address: str) -> None:
                    if via == "requests":
                        response = await asyncio.to_thread(requests.get, address, timeout=5)
                        assert response.text == "arrived"
                    else:
                        async with ClientSession() as client, client.get(address) as response:
                            assert await response.text() == "arrived"

                await get(url)
                if not allowed:
                    await get(f"http://127.0.0.1:{port}/redirect")
        finally:
            await runner.cleanup()
        if allowed:
            assert len(request_headers) == 1 and trace_id in request_headers[0]
        else:
            assert request_headers == [None, None]


def _read_resources(payloads):
    from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
    from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
        ExportMetricsServiceRequest,
    )
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

    resources = [
        ExportTraceServiceRequest.FromString(payloads["/v1/traces"]).resource_spans[0].resource,
        ExportMetricsServiceRequest.FromString(payloads["/v1/metrics"]).resource_metrics[0].resource,
        ExportLogsServiceRequest.FromString(payloads["/v1/logs"]).resource_logs[0].resource,
    ]
    return [{attr.key: attr.value.string_value for attr in resource.attributes}
            for resource in resources]


def _resource_case(case: str) -> None:
    from nora.obs.bootstrap import bootstrap

    if case == "empty_resource":
        os.environ.pop("OTEL_SERVICE_NAME", None)
        os.environ["OTEL_RESOURCE_ATTRIBUTES"] = "service.namespace=nora,service.version="
    with (
        collector() as payloads,
        bootstrap("fallback"),
        trace.get_tracer(__name__).start_as_current_span("generated"),
    ):
        logging.getLogger("generated").warning("generated log")
    for resource in _read_resources(payloads):
        assert resource["service.namespace"] == "nora"
        if case == "empty_resource":
            assert resource["service.name"] == "fallback"
            assert "service.version" not in resource
        else:
            assert resource["service.name"] == "generated-observability"
            assert resource["service.version"] == "7.0.1"


def _test_strands() -> None:
    from strands.telemetry.tracer import get_tracer

    from nora.obs.bootstrap import bootstrap

    with collector(), bootstrap("generated-nora"):
        provider = trace.get_tracer_provider()
        captured = InMemorySpanExporter()
        provider.add_span_processor(SimpleSpanProcessor(captured))
        model_tracer = get_tracer()
        assert model_tracer.tracer_provider is provider
        assert trace.get_tracer_provider() is provider
        span = model_tracer.start_model_invoke_span(
            messages=[{"role": "user", "content": [{"text": "generated"}]}],
            model_id="generated-model",
        )
        span.end()
        (model,) = captured.get_finished_spans()
        assert model.attributes["gen_ai.operation.name"] == "chat"
        assert "generated" in model.attributes["gen_ai.input.messages"]


def _log_case(case: str) -> None:
    from nora.obs.bootstrap import bootstrap
    from nora.obs.logging import setup_logging

    exporter = InMemoryLogRecordExporter()
    secret = "GENERATED_TEST_SECRET"  # noqa: S105
    setup_logging(level="INFO", secrets=[])
    # The SDK handler must scrub both the message and its structured fields.
    for handler in logging.getLogger().handlers:
        handler.setLevel(logging.CRITICAL + 1)
    with (
        collector(),
        patch("nora.obs.bootstrap.HttpLogs", return_value=exporter),
        bootstrap("generated-nora", secrets=[secret]),
    ):
        if case == "scrub":
            for name in ("nora.test", "aiohttp.client"):
                logger = logging.getLogger(name)
                try:
                    raise ValueError(f"exception {secret}")
                except ValueError:
                    logger.exception(f"message {secret}: %s", secret, extra={"extra": secret})
                logger.warning("positive control %s", name)
        else:
            with trace.get_tracer(__name__).start_as_current_span("generated") as span:
                context = span.get_span_context()
                logging.getLogger("nora.test").warning(
                    "inside a span",
                    extra={"gen_ai.conversation.id": "synthetic-room", "user.id": "synthetic-user"},
                )
        get_logger_provider().force_flush()
        records = [log.log_record for log in exporter.get_finished_logs()]
        if case == "scrub":
            assert {record.body for record in records if "positive control" in record.body} == {
                "positive control nora.test", "positive control aiohttp.client",
            }
            scrubbed = [record for record in records if "message " in record.body]
            assert len(scrubbed) == 2
            for record in scrubbed:
                assert secret not in str(record.body)
                assert secret not in json.dumps(dict(record.attributes or {}), default=str)
                assert record.body == "message ***REDACTED***: ***REDACTED***"
                assert record.attributes["extra"] == "***REDACTED***"
                assert "***REDACTED***" in record.attributes["exception"]
        else:
            (emitted,) = [record for record in records if record.body == "inside a span"]
            assert emitted.span_id == context.span_id and emitted.trace_id == context.trace_id
            assert emitted.attributes["gen_ai.conversation.id"] == "synthetic-room"
            assert emitted.attributes["user.id"] == "synthetic-user"


def _isolated(*args: str) -> None:
    env = {key: value for key, value in os.environ.items() if not key.startswith("OTEL_")}
    env.update(
        OTEL_SERVICE_NAME="generated-observability",
        OTEL_RESOURCE_ATTRIBUTES="service.namespace=nora,service.version=7.0.1",
        OTEL_SEMCONV_STABILITY_OPT_IN="gen_ai_latest_experimental,gen_ai_span_attributes_only,database",
        NO_PROXY="localhost,127.0.0.1",
    )
    result = subprocess.run(  # noqa: S603 — fixed test module
        [sys.executable, "-m", "tests.unit.obs.test_bootstrap", *args],
        env=env, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("case", ["providers", "disabled"])
def test_one_provider_per_signal_from_env_only(case) -> None:
    _isolated(case)


@pytest.mark.parametrize("client", ["requests", "aiohttp"])
def test_traceparent_reaches_an_internal_host(client) -> None:
    _isolated("internal", client)


@pytest.mark.parametrize("client", ["requests", "aiohttp"])
def test_no_traceparent_to_a_third_party_host(client) -> None:
    _isolated("external", client)


def test_secret_never_reaches_the_otlp_log_exporter() -> None:
    _isolated("scrub")


def test_log_record_carries_active_span() -> None:
    _isolated("correlate")


@pytest.mark.parametrize("case", ["resource", "empty_resource"])
def test_resource_names_service_and_release(case) -> None:
    _isolated(case)


def test_strands_spans_use_the_global_provider() -> None:
    _isolated("strands")


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["internal" | "external" as destination, client]:
            asyncio.run(_http_case(destination == "internal", client))
        case ["scrub" | "correlate" as case_name]:
            _log_case(case_name)
        case ["resource" | "empty_resource" as case_name]:
            _resource_case(case_name)
        case [case_name]:
            globals()[f"_test_{case_name}"]()
