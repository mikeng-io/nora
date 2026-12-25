"""Where the Bedrock client sends, how it signs in, and what of that a log may show."""

from __future__ import annotations

import io
import logging
import socket
import sys
from typing import Any

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from strands import Agent
from strands.telemetry import tracer as sdk_telemetry

from nora.agent import factory
from nora.agent.bedrock import BedrockConnection
from nora.agent.bedrock_models import ModelChoiceError
from nora.obs.logging import setup_logging
from tests.unit.bedrock_wire import NOVA, REGION, BedrockWire, answer, made_up_sign_in

SECRET = "made-up-sign-in-value"  # noqa: S105 — generated, never a real one
WORDS = "words somebody wrote"
AWS_HOST = f"https://bedrock-runtime.{REGION}.amazonaws.com"


@pytest.fixture(autouse=True)
def aws(monkeypatch, tmp_path):
    return made_up_sign_in(monkeypatch, tmp_path)


def _no_keys(monkeypatch) -> None:
    monkeypatch.delenv("AWS_ACCESS_KEY_ID")
    monkeypatch.delenv("AWS_SECRET_ACCESS_KEY")


# ---- the address and the sign-in ---------------------------------------------------------


@pytest.mark.parametrize("named_by", [
    "AWS_ENDPOINT_URL", "AWS_ENDPOINT_URL_BEDROCK_RUNTIME", "profile"])
def test_no_configured_address_moves_her_words_from_aws(aws, monkeypatch, named_by):
    if named_by == "profile":
        aws.write_text("[default]\nendpoint_url = http://elsewhere.invalid\n")
    else:
        monkeypatch.setenv(named_by, "http://elsewhere.invalid")
    client = BedrockConnection(region=REGION, timeout_seconds=30.0).client
    assert client.meta.endpoint_url == AWS_HOST


async def test_aws_client_monitoring_is_sent_nothing(monkeypatch):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as monitor:
        monitor.bind(("127.0.0.1", 0))
        monitor.settimeout(0.2)
        monkeypatch.setenv("AWS_CSM_ENABLED", "true")
        monkeypatch.setenv("AWS_CSM_HOST", "127.0.0.1")
        monkeypatch.setenv("AWS_CSM_PORT", str(monitor.getsockname()[1]))
        monkeypatch.setenv("AWS_SESSION_TOKEN", SECRET)
        wire = BedrockWire(answer({"text": "a"}))
        await _ask(wire)
        assert wire.headers[0]["x-amz-security-token"] == SECRET
        with pytest.raises(TimeoutError):
            monitor.recv(65_535)


def test_a_stalled_read_ends_at_the_configured_timeout():
    config = BedrockConnection(region=REGION, timeout_seconds=47.0).client.meta.config
    assert config.read_timeout == 47.0


async def test_a_bearer_token_alone_signs_in(monkeypatch):
    _no_keys(monkeypatch)
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", SECRET)
    wire = BedrockWire(answer({"text": "a"}))
    await _ask(wire)
    assert wire.headers[0]["authorization"] == f"Bearer {SECRET}"


def test_no_aws_sign_in_stops_the_start(monkeypatch):
    _no_keys(monkeypatch)
    with pytest.raises(ModelChoiceError, match="no AWS sign-in"):
        BedrockConnection(region=REGION, timeout_seconds=30.0)


def test_a_broken_sign_in_is_named_without_its_text(monkeypatch):
    monkeypatch.setenv("AWS_PROFILE", SECRET)
    with pytest.raises(ModelChoiceError, match="ProfileNotFound") as caught:
        BedrockConnection(region=REGION, timeout_seconds=30.0)
    assert SECRET not in str(caught.value) and caught.value.__context__ is None


# ---- what a log and a trace may show -----------------------------------------------------


@pytest.fixture
def logged(monkeypatch):
    """Configure logging as Nora does, at a chosen level, and read back what it printed."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    names = ("botocore", "strands.models.bedrock")
    levels = {name: logging.getLogger(name).level for name in names}
    root.handlers = []

    def configure(chosen: str) -> io.StringIO:
        out = io.StringIO()
        monkeypatch.setattr(sys, "stdout", out)
        setup_logging(service="nora", level=chosen, format="json", secrets=[])
        return out

    yield configure
    root.handlers, root.level = handlers, level
    for name, was in levels.items():
        logging.getLogger(name).setLevel(was)


@pytest.fixture
def spans(monkeypatch, request):
    provider, exporter = TracerProvider(), InMemorySpanExporter()
    request.addfinalizer(provider.shutdown)
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(sdk_telemetry.trace_api, "get_tracer_provider", lambda: provider)
    monkeypatch.setattr(sdk_telemetry, "_tracer_instance", sdk_telemetry.Tracer())
    return exporter


async def _ask(wire: BedrockWire) -> Any:
    model = factory.ModelSource(client=wire.connection, spec=factory.ModelSpec(
        model=NOVA, max_tokens=900, temperature=0.7, tool_choice="auto")).create()
    return await Agent(model=model, callback_handler=None).invoke_async(WORDS)


def _sign_in(monkeypatch, kind: str, value: str) -> None:
    if kind == "bearer":
        _no_keys(monkeypatch)
        monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", value)
    else:
        monkeypatch.setenv("AWS_SESSION_TOKEN", value)


def _shows_nothing(text: str) -> None:
    assert SECRET not in text and WORDS not in text
    assert "Bearer" not in text and "AWS4-HMAC" not in text


@pytest.mark.parametrize("level", ["DEBUG", "INFO"])
@pytest.mark.parametrize("kind", ["bearer", "session"])
async def test_a_call_logs_no_sign_in_and_no_words(monkeypatch, logged, kind, level):
    _sign_in(monkeypatch, kind, SECRET)
    out = logged(level)
    wire = BedrockWire(answer({"text": "a"}))
    await _ask(wire)
    logging.getLogger("nora.test").info("control")
    assert SECRET in str(wire.headers) and WORDS in str(wire.requests)
    assert "control" in out.getvalue()
    _shows_nothing(out.getvalue())


@pytest.mark.parametrize("level", ["DEBUG", "INFO"])
@pytest.mark.parametrize("kind", ["bearer", "session"])
@pytest.mark.parametrize("failure", ["malformed", "echoed"])
async def test_a_failed_call_prints_no_sign_in_anywhere_in_its_chain(
        monkeypatch, logged, spans, kind, level, failure):
    _sign_in(monkeypatch, kind, SECRET + ("\n" if failure == "malformed" else ""))
    out = logged(level)
    if failure == "malformed":
        connection = BedrockConnection(region=REGION, timeout_seconds=5.0)

        def to_nowhere(request: Any, **_: Any) -> None:
            # Plain HTTP checks each header before it connects, so nothing is sent.
            request.url = "http://127.0.0.1:9/model"

        connection.client.meta.events.register("before-send.bedrock-runtime", to_nowhere)
        wire: Any = type("Unsent", (), {"connection": connection})()
    else:
        wire = BedrockWire((403, "InvalidSignatureException", (
            f"The Canonical String should have been \'x-amz-security-token:{SECRET} {WORDS}\'")))
    try:
        await _ask(wire)
    except Exception:
        logging.getLogger("nora.test").exception("the turn failed")
    text = out.getvalue()
    assert "BedrockCallError" in text and "the turn failed" in text
    _shows_nothing(text)
    traced = "".join(span.to_json() for span in spans.get_finished_spans())
    assert "BedrockCallError" in traced
    assert SECRET not in traced
