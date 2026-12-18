"""A trace says WHICH CONVERSATION or PASS it belongs to, and carries its loop
and pass kind onto SDK child spans in the OTel GenAI vocabulary.

Without `session.id` and `gen_ai.conversation.id`, SigNoz cannot group turns or
reflection passes; without inherited `nora.loop` and `nora.pass_kind`, model-leaf
`chat` spans opened by Strands cannot be sliced by loop or pass kind.
"""

from __future__ import annotations

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import nora.agent.telemetry as telemetry
from nora.agent.telemetry import TraceIdentityProcessor
from nora.obs.tracing import build_sampler


@pytest.fixture
def rig():
    exporter = InMemorySpanExporter()
    provider = TracerProvider(sampler=build_sampler())
    provider.add_span_processor(TraceIdentityProcessor())
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    yield provider.get_tracer("t"), exporter
    provider.shutdown()


def _attrs(exporter: InMemorySpanExporter) -> dict[str, dict]:
    return {s.name: dict(s.attributes or {}) for s in exporter.get_finished_spans()}


def test_a_span_carrying_a_conversation_id_gets_the_session_keys(rig):
    tracer, exporter = rig
    with tracer.start_as_current_span("engagement", attributes={"nora.conversation_id": "g1/c2"}):
        pass
    got = _attrs(exporter)["engagement"]
    assert got["session.id"] == "g1/c2"
    assert got["gen_ai.conversation.id"] == "g1/c2"


def test_a_child_inherits_the_session_from_its_parent(rig):
    """The Strands spans and the `store.*` reads are opened below the root and
    never carry the id themselves; Langfuse wants it on each span."""
    tracer, exporter = rig
    with (
        tracer.start_as_current_span(
            "engagement", attributes={"nora.conversation_id": "g1/c2"},
        ),
        tracer.start_as_current_span("invoke_agent nora"),
        tracer.start_as_current_span("store.notes.standing"),
    ):
        pass
    got = _attrs(exporter)
    assert got["invoke_agent nora"]["session.id"] == "g1/c2"
    assert got["store.notes.standing"]["session.id"] == "g1/c2"


def test_an_attribute_set_after_the_span_started_is_not_seen(rig):
    """Strands opens a span, then sets `trace_attributes` on it — past
    `on_start`. So the bare `conversation_id` of `trace_attributes` stamps
    nothing on a Strands span; it gets its session from its parent. Pinned so
    nobody re-adds that key believing it works (see the installed
    strands/telemetry/tracer.py)."""
    tracer, exporter = rig
    with tracer.start_as_current_span("invoke_agent nora") as sp:
        sp.set_attribute("conversation_id", "g1/c2")
    assert "session.id" not in _attrs(exporter)["invoke_agent nora"]


def test_a_detached_span_does_not_take_another_rooms_session(rig):
    """Inheritance follows trace parentage, not the ambient span: a span started
    under an empty context inside room A's span is a new trace root and gets no
    session. The failure this guards is room B's trace filed under room A."""
    from opentelemetry.context import Context

    tracer, exporter = rig
    with (
        tracer.start_as_current_span("engagement", attributes={"nora.conversation_id": "A"}),
        tracer.start_as_current_span("detached", context=Context()),
    ):
        pass
    assert _attrs(exporter)["engagement"]["session.id"] == "A"
    assert "session.id" not in _attrs(exporter)["detached"]


def test_a_detached_trace_keeps_local_eval_custody():
    """`attached(None)` starts a new trace but carries the private eval recorder."""
    from opentelemetry import baggage
    from opentelemetry import context as otel_context

    from nora.obs.tracing import EVAL_EVIDENCE_KEY, attached

    def evidence():
        return None

    parent = otel_context.set_value(EVAL_EVIDENCE_KEY, evidence)
    token = otel_context.attach(parent)
    try:
        with attached(None):
            assert otel_context.get_value(EVAL_EVIDENCE_KEY) is evidence
            assert baggage.get_baggage("nora.eval.capture") == "true"
    finally:
        otel_context.detach(token)


def test_a_span_with_no_conversation_gets_no_session(rig):
    tracer, exporter = rig
    with tracer.start_as_current_span("cognition.query"):
        pass
    assert "session.id" not in _attrs(exporter)["cognition.query"]


@pytest.mark.parametrize("bad", ["x" * 201, "房間/頻道", ""])
def test_an_invalid_session_id_is_not_stamped(rig, bad):
    """Oversized or non-ASCII session ids are omitted rather than truncated."""
    tracer, exporter = rig
    with tracer.start_as_current_span("engagement", attributes={"nora.conversation_id": bad}):
        pass
    assert "session.id" not in _attrs(exporter)["engagement"]


@pytest.mark.parametrize(("attr", "value"), [
    ("nora.pass_id", "wake:abc123"),
    ("nora.summons_id", "sum-7"),
    ("nora.subagent.id", "job-9"),
])
def test_pass_and_job_roots_stamp_session_identity(rig, attr, value):
    """Reflection passes, summons and subagents have no room conversation_id
    or key on their own id; child SDK spans inherit that identity."""
    tracer, exporter = rig
    with (
        tracer.start_as_current_span("root", attributes={attr: value}),
        tracer.start_as_current_span("chat"),
    ):
        pass
    got = _attrs(exporter)
    assert got["root"]["session.id"] == value
    assert got["root"]["gen_ai.conversation.id"] == value
    assert got["chat"]["session.id"] == value
    assert got["chat"]["gen_ai.conversation.id"] == value


def test_loop_and_pass_kind_inherit_onto_sdk_child_spans_only(rig):
    """Model-leaf spans inherit `nora.loop` and `nora.pass_kind` from their
    root so SigNoz can slice usage by loop/pass; detached roots stay clean."""
    from opentelemetry.context import Context

    tracer, exporter = rig
    with (
        tracer.start_as_current_span(
            "wake", attributes={"nora.loop": "reflection", "nora.pass_kind": "wake"},
        ),
        tracer.start_as_current_span("chat"),
        tracer.start_as_current_span("detached", context=Context()),
    ):
        pass
    got = _attrs(exporter)
    assert got["chat"]["nora.loop"] == "reflection"
    assert got["chat"]["nora.pass_kind"] == "wake"
    assert "nora.loop" not in got["detached"]
    assert "nora.pass_kind" not in got["detached"]


def test_langfuse_observation_type_is_no_longer_stamped(rig):
    """Langfuse is retired; domain spans carry no vendor observation type."""
    tracer, exporter = rig
    with tracer.start_as_current_span("engagement.admission"):
        pass
    assert "langfuse.observation.type" not in _attrs(exporter)["engagement.admission"]


def test_a_broken_attribute_read_never_costs_the_span(rig, monkeypatch):
    """Never load-bearing: the same rule `span()` and provider setup hold."""
    tracer, exporter = rig

    def boom(*_a, **_k):
        raise RuntimeError("tracer exploded")

    monkeypatch.setattr("nora.obs.tracing._session_id_for", boom)
    with tracer.start_as_current_span("engagement", attributes={"nora.conversation_id": "a"}):
        pass
    assert "engagement" in _attrs(exporter)


def test_the_provider_that_setup_registers_carries_the_processor(registered_trace_providers):
    """As in `test_setup_agent_tracing_registers_the_provider_
    globally`: a class that exists and is tested alone proves nothing about the
    provider the deployment runs. Read the EFFECT through the provider setup
    hands to `set_tracer_provider`."""
    telemetry.setup_agent_tracing(
        sampler=build_sampler(), service_name="nora", exporter="console",
        endpoint="", headers_env="",
    )
    exporter = InMemorySpanExporter()
    provider = registered_trace_providers[0]
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    with provider.get_tracer("t").start_as_current_span(
        "engagement", attributes={"nora.conversation_id": "g1/c2"},
    ):
        pass
    assert _attrs(exporter)["engagement"]["session.id"] == "g1/c2"
