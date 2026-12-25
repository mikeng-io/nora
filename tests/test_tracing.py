import json
from types import SimpleNamespace

import pytest

from nora.obs.bootstrap import start_tracing
from nora.obs.metrics import Metrics
from nora.obs.tracing import resolve_otlp_headers, trace_attributes
from tests.builders import make_tracing_config


def test_trace_attributes_carry_the_provenance_fields(tmp_path):
    from nora.doctrine.loader import DoctrineStore
    from nora.domain.models import NormalizedMessage, TagContext
    from tests.test_doctrine_loader import write

    d = tmp_path / "p"
    d.mkdir()
    write(d, "identity.md", name="soul", order=10, body="x")
    doctrine = DoctrineStore(d, canary="C", metrics=Metrics()).get()
    msg = NormalizedMessage("signal", "g1", "group", "+1", "Miles", 1, "hi", {})
    attrs = trace_attributes(TagContext("t1", msg, None, (), 0.0), doctrine)
    assert attrs["tag_id"] == "t1"
    assert attrs["conversation_id"] == "g1"
    assert attrs["doctrine_sha256"] == doctrine.sha256


def test_trace_attributes_never_carry_message_content(tmp_path):
    from nora.doctrine.loader import DoctrineStore
    from nora.domain.models import NormalizedMessage, TagContext
    from tests.test_doctrine_loader import write

    d = tmp_path / "p"
    d.mkdir()
    write(d, "identity.md", name="soul", order=10, body="x")
    msg = NormalizedMessage("signal", "g1", "group", "+1", "Miles", 1, "a private thing", {})
    attrs = trace_attributes(TagContext("t1", msg, None, (), 0.0),
                             DoctrineStore(d, canary="C", metrics=Metrics()).get())
    assert "a private thing" not in json.dumps(attrs)


def test_resolve_headers_is_none_when_headers_env_is_unset():
    assert resolve_otlp_headers("") is None


def test_resolve_headers_is_none_when_the_named_env_var_is_absent(monkeypatch):
    monkeypatch.delenv("NORA_TEST_OTLP_HEADERS", raising=False)
    assert resolve_otlp_headers("NORA_TEST_OTLP_HEADERS") is None


def test_resolve_headers_parses_the_otel_header_env_shape(monkeypatch):
    monkeypatch.setenv("NORA_TEST_OTLP_HEADERS", "Authorization=Basic%20abc123")
    assert resolve_otlp_headers("NORA_TEST_OTLP_HEADERS") == {"authorization": "Basic abc123"}


@pytest.mark.parametrize("value", [
    "Authorization=Basic made-up", "Authorization=Basic made-up,x-ok=1",
])
def test_a_header_that_cannot_be_read_is_named_as_missing_and_never_quoted(
    monkeypatch, caplog, value,
):
    monkeypatch.setenv("NORA_TEST_OTLP_HEADERS", value)
    assert "authorization" not in resolve_otlp_headers("NORA_TEST_OTLP_HEADERS")
    assert "a header for the trace collector is left out" in caplog.text
    assert "made-up" not in caplog.text


def test_a_collector_nobody_answers_at_does_not_stop_the_start(registered_trace_providers):
    """The replay of a leaked exporter begins here: only a network one shows in a later test."""
    start_tracing(
        make_tracing_config(
            enabled=True, exporter="otlp_http", endpoint="http://127.0.0.1:1/v1/traces"),
        service_name="nora", service_version="", environment="", credentials={})
    assert len(registered_trace_providers) == 1


def test_starting_registers_a_provider_that_keeps_every_root_and_names_its_session(
    tmp_path, registered_trace_providers,
):
    """Without the registration every span of the process is a silent no-op."""
    written = tmp_path / "spans.jsonl"
    start_tracing(
        make_tracing_config(enabled=True, endpoint=str(written)), service_name="nora",
        service_version="", environment="", credentials={})
    (provider,) = registered_trace_providers
    assert "NoraEveryRootIsRecorded" in provider.sampler.get_description()
    with provider.get_tracer("nora").start_as_current_span(
            "engagement", attributes={"nora.conversation_id": "g1/c2"}):
        pass
    assert provider.force_flush()
    exported = json.loads(written.read_text(encoding="utf-8"))
    assert exported["resource"]["attributes"]["service.name"] == "nora"
    assert exported["attributes"]["session.id"] == "g1/c2"


@pytest.mark.parametrize("fault", [
    {"exporter": "not-a-real-exporter"}, {"exporter": "file", "endpoint": "/nowhere/spans.jsonl"},
])
def test_a_wrong_setting_costs_the_traces_and_never_the_process(
    registered_trace_providers, caplog, fault,
):
    settings = SimpleNamespace(**{
        "enabled": True, "exporter": "file", "endpoint": "", "headers_env": "",
        "aws_log_group": "", **fault})
    start_tracing(settings, service_name="nora", service_version="", environment="",
                  credentials={})
    assert registered_trace_providers == []
    assert "tracing setup failed" in caplog.text
