"""An agent on Amazon Bedrock keeps every guarantee the chat-completions path gives. Each test
runs the real SDK model and the real AWS client against `BedrockWire`."""

from __future__ import annotations

import asyncio
import json
import threading
from typing import Any

import pytest
from botocore.exceptions import (
    ConnectionClosedError,
    EndpointConnectionError,
    HTTPClientError,
    ReadTimeoutError,
)
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from strands.telemetry import tracer as sdk_telemetry
from strands.types.exceptions import ContextWindowOverflowException, ModelThrottledException

from nora.agent import bedrock, factory, tool_choice
from nora.agent.bedrock import BedrockCallError
from nora.agent.bedrock_models import MODELS, ModelChoiceError, facts_for
from nora.agent.guards import ReplyGuard
from nora.agent.ports import ToolSpec, adapt
from nora.agent.reasoning_strip import dropped_reasoning_blocks
from nora.agent.telemetry import _model_error
from nora.app.agent_runner import LiveAgentRunner
from nora.app.raw_clients import _SourceCompletionClient
from nora.doctrine.loader import Doctrine
from nora.domain.models import NormalizedMessage, TagContext
from nora.domain.run_budget import RunBudget, RunBudgetError, active_run_budget
from nora.obs.metrics import Metrics
from tests.fakes import limits_end_once
from tests.unit.bedrock_wire import (
    ERGO,
    NOVA,
    USAGE,
    BedrockWire,
    answer,
    frame,
    made_up_sign_in,
)

DASH = "\u2014"
HELLO = [{"role": "user", "content": [{"text": "hello"}]}]
TOOLS = [{"name": "message_send", "description": f"Send it {DASH} now",
          "inputSchema": {"json": {"type": "object", "properties": {}}}}]


@pytest.fixture(autouse=True)
def _signed_in(monkeypatch, tmp_path):
    made_up_sign_in(monkeypatch, tmp_path)


def _source(wire: BedrockWire, model: str = NOVA, **spec: Any) -> factory.ModelSource:
    settings = {"max_tokens": 9000, "temperature": 0.7, "reasoning_effort": "none",
                "tool_choice": tool_choice.AFTER_SPEAKING, **spec}
    return factory.ModelSource(
        client=wire.connection, spec=factory.ModelSpec(model=model, **settings))


async def _call(model: Any, messages: Any = HELLO, **kwargs: Any) -> list[Any]:
    return [event async for event in model.stream(messages, TOOLS, "system", **kwargs)]


def _choice(request: dict[str, Any]) -> dict[str, Any]:
    return request["toolConfig"]["toolChoice"]


# ---- a whole turn ------------------------------------------------------------------------


def _use(name: str, call: str, **arguments: Any) -> dict[str, Any]:
    return {"toolUse": {"toolUseId": call, "name": name, "input": arguments}}


async def _turn(wire: BedrockWire, *, terminal: bool, **spec: Any) -> Any:
    async def message_send(more: bool = False) -> str:
        """Send."""
        return "sent"

    message = NormalizedMessage(
        platform="signal", conversation_id="g1", conversation_type="group", sender_id="+852111",
        sender_name="Miles", timestamp=1, body="hi", raw={})
    ends = frozenset({"message_send"}) if terminal else frozenset()
    return await LiveAgentRunner(
        models=_source(wire, **spec), retry=factory.build_retry_policy(timeout_seconds=30.0),
    ).invoke(
        doctrine=Doctrine(sections=(), text="d", doctrine_text="d", sha256="0",
                          runtime_context="", loaded_at=0.0),
        tools=[adapt(ToolSpec(name="message_send", description="Send.", schema={},
                              call=message_send, budget=3, terminal=terminal))],
        pre_fill=[], tag_message="<message_to_consider/>", trace_attributes={},
        guard=ReplyGuard(conversation_id="g1", budgets={"message_send": 3}, terminal=ends,
                         metrics=Metrics()),
        ctx=TagContext(tag_id="t", message=message, tagger=None, transcript=(), started_at=0.0),
        limits={"turns": 6, "output_tokens": 12_000, "total_tokens": 64_000})


async def test_a_turn_requires_a_tool_until_she_has_spoken_and_sends_the_result_back():
    wire = BedrockWire(answer(_use("message_send", "t1", more=True), stop="tool_use"),
                       answer({"text": "done"}))
    await _turn(wire, terminal=True, tool_choice=tool_choice.FIRST_CALL)

    first, second = wire.requests
    assert _choice(first) == {"any": {}}
    assert _choice(second) == {"auto": {}}
    result = second["messages"][-1]["content"][0]["toolResult"]
    assert result["toolUseId"] == "t1" and "sent" in json.dumps(result["content"])


@pytest.mark.parametrize("reasoning", [
    {"text": f"first {DASH} then"},
    {"text": f"first {DASH} then", "signature": "c2lnbmVk"},
    {"redactedContent": "c2VjcmV0"},
])
async def test_reasoning_goes_back_unchanged_with_its_own_message(reasoning):
    wire = BedrockWire(
        answer({"reasoningContent": reasoning}, _use("message_send", "t1"), stop="tool_use"),
        answer({"text": "done"}))
    await _turn(wire, terminal=False, model=ERGO, reasoning_effort="low")

    sent = [m for m in wire.requests[1]["messages"] if m["role"] == "assistant"]
    expected = (reasoning if "redactedContent" in reasoning else {"reasoningText": reasoning})
    assert sent[0]["content"][0] == {"reasoningContent": expected}
    assert "toolUse" in sent[0]["content"][1]


def test_the_strip_counter_reads_what_converse_carries():
    model = _source(BedrockWire()).create()
    blocks = [{"reasoningContent": {"reasoningText": {"text": "why"}}},
              {"reasoningContent": {"redactedContent": b"x"}}, {"text": "hi"}]
    messages = [{"role": "assistant", "content": blocks}]
    assert dropped_reasoning_blocks(model, messages) == 0

    model._rejects_reasoning_block = lambda _: True
    assert dropped_reasoning_blocks(model, messages) == 2


# ---- the request -------------------------------------------------------------------------


async def test_what_aws_may_keep_is_marked_where_the_model_takes_a_mark():
    """After the system prompt, which no turn changes, and after the turn's own message, which each
    later call of the turn sends again at the same place. Never after a tool's result."""
    mark = {"cachePoint": {"type": "default"}}
    wire = BedrockWire(
        answer(_use("message_send", "t1"), stop="tool_use"), answer({"text": "done"}))
    await _turn(wire, terminal=False)
    first, second = wire.requests
    for request in (first, second):
        assert request["system"][-1] == mark and request["system"].count(mark) == 1
        assert mark not in request["toolConfig"]["tools"]
        marked = [at for at, message in enumerate(request["messages"])
                  if mark in message["content"]]
        assert marked == [len(first["messages"]) - 1]
    assert any("toolResult" in block for block in second["messages"][-1]["content"])
    # What the first call had kept is what the second one begins with.
    assert second["messages"][:len(first["messages"])] == first["messages"]

    ergo = BedrockWire(answer({"text": "done"}))
    await _call(_source(ergo, ERGO, reasoning_effort="low").create())
    assert "cachePoint" not in json.dumps(ergo.requests)


async def test_a_named_tool_and_no_tool_take_converses_form():
    wire = BedrockWire(answer({"text": "a"}), answer({"text": "b"}))
    model = _source(wire).create()
    assert tool_choice.force(model, "message_send")
    await _call(model)
    model.update_config(params={**model.get_config()["params"], "tool_choice": "none"})
    await _call(model)
    assert _choice(wire.requests[0]) == {"tool": {"name": "message_send"}}
    assert "toolConfig" not in wire.requests[1]


async def test_ergo_can_be_made_to_call_a_tool_while_it_reasons():
    wire = BedrockWire(answer({"text": "a"}), answer({"text": "b"}))
    model = _source(wire, ERGO, tool_choice="required", reasoning_effort="low",
                    max_tokens=8192).create()
    await _call(model)
    assert tool_choice.force(model, "message_send")
    await _call(model)
    assert [*map(_choice, wire.requests)] == [{"any": {}}, {"tool": {"name": "message_send"}}]


async def test_she_reads_no_em_dash_and_her_past_calls_are_verbatim():
    wire = BedrockWire(answer({"text": "a"}))
    said = {"toolUseId": "t1", "name": "message_send", "input": {"text": f"one {DASH} two"}}
    await _call(_source(wire).create(), [
        {"role": "user", "content": [{"text": f"look {DASH} here"}]},
        {"role": "assistant", "content": [{"toolUse": said}]},
        {"role": "user", "content": [{"toolResult": {
            "toolUseId": "t1", "status": "success", "content": [{"text": f"ok {DASH} sent"}]}}]},
    ])
    (request,) = wire.requests
    assert request["messages"][1]["content"] == [{"toolUse": said}]
    request["messages"].pop(1)
    assert DASH not in json.dumps(request, ensure_ascii=False)
    assert "look, here" in json.dumps(request)
    assert "Send it, now" in json.dumps(request)


@pytest.mark.parametrize(("model", "effort", "inference", "fields"), [
    (NOVA, "none", {"maxTokens": 9000, "temperature": 0.7}, None),
    (NOVA, "medium", {"maxTokens": 9000, "temperature": 0.7},
     {"reasoningConfig": {"type": "enabled", "maxReasoningEffort": "medium"}}),
    (ERGO, "medium", {"maxTokens": 9000}, None),
])
async def test_limit_temperature_and_effort_take_the_form_the_model_accepts(
        model, effort, inference, fields):
    wire = BedrockWire(answer({"text": "a"}))
    await _call(_source(wire, model, reasoning_effort=effort).create())
    (request,) = wire.requests
    assert request["inferenceConfig"] == inference
    assert request.get("additionalModelRequestFields") == fields


async def test_a_text_only_check_runs_on_the_same_source():
    wire = BedrockWire(answer({"text": '{"verdict": "consistent"}'}))
    client = _SourceCompletionClient(
        models=_source(wire), timeout_seconds=10.0, agent_name="lesson-check")
    got = await client.complete(system="law", prompt="lesson")
    assert (client.model, got.content) == (NOVA, '{"verdict": "consistent"}')
    assert "toolConfig" not in wire.requests[0]


# ---- counts, retries, cancellation -------------------------------------------------------


async def test_the_trace_counts_cached_tokens_as_input_and_apart(monkeypatch, request):
    provider, spans = TracerProvider(), InMemorySpanExporter()
    request.addfinalizer(provider.shutdown)
    provider.add_span_processor(SimpleSpanProcessor(spans))
    monkeypatch.setattr(sdk_telemetry.trace_api, "get_tracer_provider", lambda: provider)
    monkeypatch.setattr(sdk_telemetry, "_tracer_instance", sdk_telemetry.Tracer())
    wire = BedrockWire(answer({"text": "a"}, usage={
        "inputTokens": 10, "outputTokens": 4, "totalTokens": 14,
        "cacheReadInputTokens": 100, "cacheWriteInputTokens": 7}))
    await _turn(wire, terminal=False)

    (counts,) = [span.attributes for span in spans.get_finished_spans()
                 if span.attributes.get("gen_ai.operation.name") == "chat"]
    prefix = "gen_ai.usage."
    assert {key.removeprefix(prefix): value for key, value in counts.items()
            if key.startswith(prefix)}.items() >= {
        "input_tokens": 117, "output_tokens": 4, "total_tokens": 121,
        "cache_read_input_tokens": 100, "cache_write_input_tokens": 7}.items()


@pytest.mark.parametrize("failure", [
    (429, "ThrottlingException"), (503, "ServiceUnavailableException"),
    (408, "ModelTimeoutException"), (409, "ConflictException"),
    EndpointConnectionError(endpoint_url="https://bedrock.invalid"),
    ReadTimeoutError(endpoint_url="https://bedrock.invalid"),
    ConnectionClosedError(endpoint_url="https://bedrock.invalid"),
    lambda: [frame(("throttlingException", {"message": "slow down"}))]])
async def test_a_transient_failure_is_one_attempt_handed_to_noras_retry_policy(failure):
    wire = BedrockWire(failure, answer({"text": "a"}))
    with pytest.raises(ModelThrottledException):
        await _call(_source(wire).create())
    assert len(wire.requests) == 1


async def test_a_refused_request_is_not_retried_and_says_which_field_and_status():
    wire = BedrockWire((400, "ValidationException", (
        "This model doesn't support the toolConfig.toolChoice.any field. Remove it, hello.")))
    with pytest.raises(BedrockCallError) as caught:
        await _call(_source(wire).create())
    assert len(wire.requests) == 1
    assert str(caught.value).startswith("Bedrock refused the call: ValidationException (HTTP 400")
    assert str(caught.value).endswith("does not support toolConfig.toolChoice.any")
    assert _model_error(caught.value).endswith("(HTTP 400)")


async def test_a_history_too_long_for_the_model_is_told_apart_so_it_can_be_trimmed():
    wire = BedrockWire(
        (400, "ValidationException", "Input is too long for requested model."))
    with pytest.raises(ContextWindowOverflowException):
        await _call(_source(wire).create())
    assert len(wire.requests) == 1


async def test_a_request_that_cannot_be_built_is_not_retried():
    wire = BedrockWire(HTTPClientError(error=ValueError("Invalid header value")))
    with pytest.raises(BedrockCallError, match="HTTPClientError"):
        await _call(_source(wire).create())


@pytest.mark.parametrize("name", ["throttlingException", "internalServerException"])
async def test_nothing_is_retried_once_output_began(name):
    wire = BedrockWire(lambda: [
        frame(("messageStart", {"role": "assistant"})), frame((name, {"message": "late"}))])
    with pytest.raises(BedrockCallError, match=name):
        await _call(_source(wire).create())


async def test_cancelling_a_turn_closes_the_stream_it_was_reading():
    held = threading.Event()

    def chunks():
        yield frame(("messageStart", {"role": "assistant"}))
        held.wait(10)
        yield frame(("contentBlockDelta", {"contentBlockIndex": 0, "delta": {"text": "late"}}))
        yield frame(("contentBlockStop", {"contentBlockIndex": 0}))

    wire = BedrockWire(chunks)
    task = asyncio.create_task(_call(_source(wire).create()))
    await asyncio.to_thread(wire.arrived.wait, 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    held.set()
    assert await asyncio.to_thread(wire.bodies[0].closed.wait, 10)


# ---- the run budget ----------------------------------------------------------------------


@pytest.fixture
def budget():
    installed = RunBudget(max_requests=2, max_output_tokens=20_000)
    token = active_run_budget.set(installed)
    yield installed
    active_run_budget.reset(token)


async def test_the_run_budget_counts_each_attempt_and_refuses_before_the_network(budget):
    wire = BedrockWire(*[answer({"text": "a"})] * 3)
    model = _source(wire).create()
    await _call(model)
    await _call(model)
    assert (budget.requests, budget.input_bytes) == (2, sum(wire.sizes))
    assert (budget.input_tokens, budget.output_tokens) == (
        2 * USAGE["inputTokens"], 2 * USAGE["outputTokens"])
    budget.finished()
    with pytest.raises(RunBudgetError, match="model requests 3 > 2"):
        await _call(model)
    assert len(wire.requests) == 2


async def test_an_attempt_without_usage_is_charged_at_its_ceiling(budget):
    wire = BedrockWire((503, "ServiceUnavailableException"), answer({"text": "a"}, usage=None))
    model = _source(wire).create()
    with pytest.raises(ModelThrottledException):
        await _call(model)
    assert (budget.indeterminate_attempts, budget.output_tokens) == (1, 9000)
    with pytest.raises(RunBudgetError, match="without usage"):
        await _call(model)
    assert (budget.indeterminate_attempts, budget.output_tokens) == (2, 18_000)


async def test_a_second_attempt_inside_one_call_charges_the_first_at_its_ceiling(budget):
    wire = BedrockWire((400, "ValidationException", (
        "Conversation blocks and tool result blocks cannot be provided in the same turn.")),
        answer({"text": "a"}))
    said = {"toolUseId": "t1", "name": "message_send", "input": {}}
    await _call(_source(wire).create(), [
        *HELLO, {"role": "assistant", "content": [{"toolUse": said}]},
        {"role": "user", "content": [{"toolResult": {
            "toolUseId": "t1", "status": "success", "content": [{"text": "sent"}]}}]},
        *HELLO])
    assert (budget.requests, budget.indeterminate_attempts) == (2, 1)
    assert budget.output_tokens == 9000 + USAGE["outputTokens"]
    budget.finished()


async def test_the_client_itself_sends_nothing_uncounted_under_a_run_budget(budget):
    wire = BedrockWire(answer({"text": "a"}))
    with pytest.raises(RunBudgetError, match="outside a model call"):
        await asyncio.to_thread(
            wire.connection.client.converse_stream, modelId=NOVA, messages=HELLO)
    assert wire.requests == []


async def test_the_run_budgets_deadline_ends_a_stalled_stream(monkeypatch):
    held, stalls = threading.Event(), asyncio.Event()
    loop = asyncio.get_running_loop()
    limits_end_once(monkeypatch, bedrock, stalls)

    def chunks():
        yield frame(("messageStart", {"role": "assistant"}))
        loop.call_soon_threadsafe(stalls.set)
        held.wait(60)

    budget = RunBudget(max_requests=2, deadline=0.2, monotonic=lambda: 0.0)
    token = active_run_budget.set(budget)
    try:
        with pytest.raises(RunBudgetError, match="deadline during stream"):
            await _call(_source(BedrockWire(chunks)).create())
    finally:
        held.set()
        active_run_budget.reset(token)
    assert budget.indeterminate_attempts == 1


# ---- what a model does not accept --------------------------------------------------------


@pytest.mark.parametrize(("model", "spec", "named"), [
    (NOVA, {"tool_choice": "required", "reasoning_effort": "low"}, 'reasoning_effort to "none"'),
    (ERGO, {"reasoning_effort": "none"}, "reasoning_effort = 'none'"),
    (NOVA, {"reasoning_effort": "high"}, "reasoning_effort = 'high'"),
    (ERGO, {"reasoning_effort": "low", "max_tokens": 2000}, "max_tokens from 8192"),
    (NOVA, {"max_tokens": 64_001}, "to 64000"),
    (NOVA, {"temperature": 1.5}, "temperature from 0.0 to 1.0, not 1.5"),
    ("amazon.ergo-1.0", {}, "use global.amazon.ergo-1.0"),
    ("us.amazon.nova-2-lite-v1:0", {}, "from the Region ap-southeast-1"),
    ("nova-2-lite", {}, "is not a Bedrock model Nora knows"),
])
def test_a_source_refuses_what_its_model_does_not_accept(model, spec, named):
    with pytest.raises(ModelChoiceError, match=named):
        _source(BedrockWire(), model, **spec)


@pytest.mark.parametrize(("model", "region"), [
    *[(NOVA, region) for region in (
        "af-south-1", "sa-east-1", "eu-central-2", "ap-south-2", "mx-central-1", "me-south-1",
        "ap-east-1")],
    ("eu.amazon.nova-2-lite-v1:0", "eu-west-2"), ("jp.amazon.nova-2-lite-v1:0", "ap-northeast-2"),
    ("us.amazon.nova-2-lite-v1:0", "us-gov-west-1"),
    (ERGO, "ap-east-1"), (ERGO, "me-central-1"), ("us.amazon.ergo-1.0", "ca-central-1"),
    ("us.amazon.ergo-1.0", "us-gov-west-1"),
])
def test_a_region_aws_does_not_list_for_the_profile_is_refused(model, region):
    with pytest.raises(ModelChoiceError, match=f"from the Region {region}"):
        facts_for(model, region)


@pytest.mark.parametrize("facts", MODELS, ids=lambda facts: facts.model)
def test_every_listed_region_may_call_its_profile(facts):
    for prefix, regions in facts.profiles.items():
        for region in regions:
            assert facts_for(f"{prefix}.{facts.model}", region) is facts


def test_a_forced_tool_a_running_model_does_not_take_leaves_its_choice_alone():
    model = _source(BedrockWire(), NOVA, reasoning_effort="low").create()
    assert not tool_choice.force(model, "message_send")
    assert model.get_config()["params"]["tool_choice"] == tool_choice.AFTER_SPEAKING


