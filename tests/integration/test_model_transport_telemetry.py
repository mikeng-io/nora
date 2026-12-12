"""Native telemetry and private transport capture through synthetic model clients."""

import gzip
import json

import httpx
import httpx2
import pytest
from openai import BadRequestError
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import BaseModel
from strands import tool
from strands.telemetry import tracer as sdk_telemetry
from strands.types.exceptions import ContextWindowOverflowException, EventLoopException

from nora.agent import factory
from nora.app.raw_clients import _StructuredCompletionClient
from nora.subject.sandbox import eval_host_lock
from tests.integration import eval_observability_env as env
from tests.integration.eval_observability_env import evidence_root as evidence_root

_MODEL = "generated-model"
_PROMPT = "generated operator prompt"
_SYSTEM = "generated system instructions"
_ANSWER = "generated provider reply"
_ERROR = "generated private provider failure"
_OPER = "gen_ai.operation.name"
_OVERLAY = "gen_ai_latest_experimental,gen_ai_span_attributes_only"


@pytest.fixture
def exporter(monkeypatch, request):
    options = getattr(request, "param", None)
    if options is None:
        monkeypatch.delenv("OTEL_SEMCONV_STABILITY_OPT_IN", raising=False)
    else:
        monkeypatch.setenv("OTEL_SEMCONV_STABILITY_OPT_IN", options)
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(sdk_telemetry.trace_api, "get_tracer_provider", lambda: provider)
    monkeypatch.setattr(sdk_telemetry, "_tracer_instance", sdk_telemetry.Tracer())
    yield exporter
    provider.shutdown()


def _client(http_client):
    client = factory.create_client(base_url="https://generated.invalid/v1",
                                   api_key="generated", http_client=http_client)
    client.max_retries = 0
    return client


def _agent(client, tools=(), *, stream=True):
    model = factory.create_model_provider(model=_MODEL, max_tokens=100, temperature=0,
                                          client=client, tool_choice="auto")
    model.update_config(stream=stream)
    return env.tool_agent(model=model, system_prompt=_SYSTEM, tools=list(tools),
                          trace_attributes={}, retry=factory.build_retry_policy(timeout_seconds=5))


def _json_response(content: str, tool_calls=None):
    return httpx.Response(200, json={
        "id": "generated-response", "model": _MODEL, "created": 0,
        "object": "chat.completion", "choices": [{"index": 0,
            "message": {"role": "assistant", "content": content, "tool_calls": tool_calls},
            "finish_reason": "tool_calls" if tool_calls else "stop"}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15},
    })


def _assert_no_wire_events(spans):
    assert spans
    wire_names = {"nora.model.request", "transport_started", "transport_response",
                  "transport_finished", "model_response_choice"}
    for span in spans:
        assert "nora.model.request.body" not in span.attributes
        assert all(event.name not in wire_names and not event.name.startswith("nora.eval.")
                   for event in span.events)
        assert all("nora.model.request.body" not in event.attributes for event in span.events)


@pytest.mark.parametrize(("exporter", "span_attributes"),
                         [(None, False), (_OVERLAY, True)], ids=["default", "signoz"],
                         indirect=["exporter"])
async def test_production_agent_exports_native_messages_and_choices(exporter, span_attributes):
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda _: _json_response(_ANSWER)
    )) as transport:
        result = await _agent(_client(transport), stream=False).invoke_async(_PROMPT)
    assert result.message["content"] == [{"text": _ANSWER}]
    spans = exporter.get_finished_spans()
    chat, = [span for span in spans if span.attributes.get(_OPER) == "chat"]
    agent, = [span for span in spans if span.attributes.get(_OPER) == "invoke_agent"]
    assert chat.attributes["gen_ai.usage.input_tokens"] == 12
    if span_attributes:
        assert json.loads(chat.attributes["gen_ai.input.messages"]) == [
            {"role": "user", "parts": [{"type": "text", "content": _PROMPT}]}]
        assert json.loads(chat.attributes["gen_ai.system_instructions"]) == [
            {"type": "text", "content": _SYSTEM}]
        for span, answer in ((chat, _ANSWER), (agent, str(result))):
            assert json.loads(span.attributes["gen_ai.output.messages"]) == [
                {"role": "assistant", "parts": [{"type": "text", "content": answer}],
                 "finish_reason": "end_turn"}]
    else:
        events = {event.name: dict(event.attributes) for event in chat.events}
        assert json.loads(events["gen_ai.user.message"]["content"]) == [{"text": _PROMPT}]
        assert json.loads(events["gen_ai.system.message"]["content"]) == [{"text": _SYSTEM}]
        chat_choice, = [event for event in chat.events if event.name == "gen_ai.choice"]
        agent_choice, = [event for event in agent.events if event.name == "gen_ai.choice"]
        assert json.loads(chat_choice.attributes["message"]) == [{"text": _ANSWER}]
        assert agent_choice.attributes["message"] == str(result)
        assert chat_choice.attributes["finish_reason"] == agent_choice.attributes[
            "finish_reason"] == "end_turn"
    _assert_no_wire_events(spans)


@pytest.mark.parametrize("path", ["raw-success", "raw-error", "structured-error",
                                 "stream-error", "agent-http-error"])
async def test_uncaptured_transport_adds_no_text_and_provider_errors_are_safe(exporter, path):
    class Result(BaseModel):
        value: str

    failure = RuntimeError(_ERROR)

    def respond(request):
        if path == "raw-success":
            return _json_response(_ANSWER)
        if path == "stream-error":
            wire = env.SplitModelBody(env.model_sse(_ANSWER), error=failure)
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=wire)
        return httpx.Response(400, json={"error": {"message": _ERROR}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as transport:
        client = _client(transport)
        if path.startswith("raw-"):
            raw = _StructuredCompletionClient(
                client=client, model=_MODEL, max_tokens=100, temperature=0,
                timeout_seconds=5, reasoning_effort="none")
            if path == "raw-success":
                assert (await raw.complete(system=_SYSTEM, prompt=_PROMPT)).content == _ANSWER
            else:
                with pytest.raises(BadRequestError, match=_ERROR):
                    await raw.complete(system=_SYSTEM, prompt=_PROMPT)
        else:
            agent = _agent(client)
            if path == "structured-error":
                with pytest.raises(BadRequestError, match=_ERROR):
                    async for _ in agent.model.structured_output(
                        Result, [{"role": "user", "content": [{"text": _PROMPT}]}]):
                        pass
            elif path == "stream-error":
                with pytest.raises(RuntimeError, match=_ERROR) as caught:
                    await agent.invoke_async(_PROMPT)
                assert caught.value is failure
            else:
                with pytest.raises(BadRequestError, match=_ERROR) as caught:
                    await agent.invoke_async(_PROMPT)
                assert caught.value.status_code == 400
    spans = exporter.get_finished_spans()
    assert any(span.name == "chat" for span in spans)
    _assert_no_wire_events(spans)
    assert all(_ERROR not in span.to_json() for span in spans)
    if path == "raw-success":
        chat, = [span for span in spans if span.name == "chat"]
        assert _PROMPT in chat.to_json() and _ANSWER in chat.to_json()
    else:
        errors = {span.attributes.get(_OPER): span.status for span in spans
                  if span.status.status_code is trace.StatusCode.ERROR}
        operations = {"chat", "invoke_agent", "execute_event_loop_cycle"} if path in (
            "stream-error", "agent-http-error") else {"chat"}
        assert errors.keys() == operations
        expected = "RuntimeError" if path == "stream-error" else "BadRequestError (HTTP 400)"
        assert all(status.description == expected for status in errors.values())


def _assert_safe_wrapped_failure(exporter, wrapper, provider):
    spans = exporter.get_finished_spans()
    assert [span.name for span in spans if _ERROR in span.to_json()] == []
    errors = {span.attributes.get(_OPER): span.status.description for span in spans
              if span.status.status_code is trace.StatusCode.ERROR}
    assert errors == {
        "chat": f"{provider} (HTTP 400)",
        "execute_event_loop_cycle": f"{provider} (HTTP 400)",
        "invoke_agent": f"{wrapper} (HTTP 400)",
    }


async def test_post_tool_provider_failure_preserves_caller_and_safe_spans(exporter):
    @tool
    def return_result() -> str:
        """Return a generated tool result."""
        return "generated tool result"

    failure = httpx.Response(400, json={"error": {"message": _ERROR}})
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return _json_response("", tool_calls=[{
                "id": "generated-call", "type": "function",
                "function": {"name": "return_result", "arguments": "{}"},
            }])
        return failure

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as transport:
        agent = _agent(_client(transport), [return_result], stream=False)
        with pytest.raises(EventLoopException, match=_ERROR) as caught:
            await agent.invoke_async(_PROMPT)
    assert len(requests) == 2
    assert requests[1]["messages"][-1]["role"] == "tool"
    original = caught.value.original_exception
    assert caught.value.__cause__ is original
    assert isinstance(original, BadRequestError) and original.response is failure
    _assert_safe_wrapped_failure(exporter, "EventLoopException", "BadRequestError")


async def test_context_overflow_preserves_caller_and_safe_spans(exporter):
    failure = httpx.Response(400, json={"error": {
        "message": _ERROR, "code": "context_length_exceeded",
    }})
    requests = []

    def respond(request):
        requests.append(request)
        return failure

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as transport:
        # A single pinned prompt leaves the real sliding window nothing to trim.
        agent = _agent(_client(transport))
        with pytest.raises(ContextWindowOverflowException, match="Unable to trim") as caught:
            await agent.invoke_async(_PROMPT)
    assert len(requests) == 1
    overflow = caught.value.__cause__
    assert isinstance(overflow, ContextWindowOverflowException)
    original = overflow.__cause__
    assert isinstance(original, BadRequestError) and original.response is failure
    assert _ERROR in str(original)
    _assert_safe_wrapped_failure(exporter, "ContextWindowOverflowException",
                                 "ContextWindowOverflowException")


async def test_raw_failure_retains_the_sdk_end_timestamp(exporter):
    response = httpx.Response(400, json={"error": {"message": _ERROR}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response)) as transport:
        raw = _StructuredCompletionClient(
            client=_client(transport), model=_MODEL, max_tokens=100, temperature=0,
            timeout_seconds=5, reasoning_effort="none")
        with pytest.raises(BadRequestError, match=_ERROR):
            await raw.complete(system=_SYSTEM, prompt=_PROMPT)
    chat, = [span for span in exporter.get_finished_spans() if span.name == "chat"]
    assert chat.status.description == "BadRequestError (HTTP 400)"
    assert chat.attributes.get("gen_ai.event.end_time")


async def test_tool_failure_retains_its_native_exception_event(exporter):
    marker = "generated tool failure"

    @tool
    def fail_tool() -> None:
        """Raise a generated tool error."""
        raise ValueError(marker)

    responses = iter([
        _json_response("", tool_calls=[{"id": "generated-call", "type": "function",
                                      "function": {"name": "fail_tool", "arguments": "{}"}}]),
        _json_response(_ANSWER),
    ])
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda _: next(responses)
    )) as transport:
        result = await _agent(_client(transport), [fail_tool], stream=False).invoke_async(_PROMPT)
    assert result.message["content"] == [{"text": _ANSWER}]
    span, = [span for span in exporter.get_finished_spans()
             if span.name == "execute_tool fail_tool"]
    assert marker in span.status.description
    exception, = [event for event in span.events if event.name == "exception"]
    assert marker in exception.attributes["exception.message"]
    assert marker in exception.attributes["exception.stacktrace"]


@pytest.mark.parametrize("http", [httpx, httpx2], ids=["httpx", "httpx2"])
async def test_capture_transport_matches_the_selected_http_library(http):
    async with http.AsyncClient(transport=http.MockTransport(
        lambda _: http.Response(200)
    )) as transport:
        client = _client(transport)
        selected = client._client._transport_for_url(client.base_url)
        assert isinstance(selected, http.AsyncBaseTransport)


async def test_gzip_capture_flushes_once_when_sdk_closes_at_done(evidence_root, monkeypatch):
    from httpx._decoders import GZipDecoder

    raw = env.model_sse(_ANSWER, finish="stop") + b"data: [DONE]\n\n"
    wire = env.SplitModelBody(gzip.compress(raw), error=AssertionError("read past SSE DONE"))
    flushes = []
    flush = GZipDecoder.flush

    def observe_flush(decoder):
        terminal_written = any(row["kind"] == "transport_finished" for row in env.rows(evidence))
        flushes.append((wire.closed, terminal_written))
        return flush(decoder)

    monkeypatch.setattr(GZipDecoder, "flush", observe_flush)

    def respond(request):
        return httpx.Response(200, stream=wire, extensions={"http_version": b"HTTP/2"},
                              headers={"content-type": "text/event-stream",
                                       "content-encoding": "gzip"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as transport:
        env.backbone._prefill_capture()
        with eval_host_lock() as fd:
            evidence = env.capture(fd)
            with evidence.capture(trace.get_tracer_provider()):
                stream = await _client(transport).chat.completions.create(
                    model=_MODEL, messages=[], stream=True)
                chunks = [chunk async for chunk in stream]
                await stream.aclose()
    assert [chunk.choices[0].delta.content for chunk in chunks] == [_ANSWER]
    assert wire.closed
    terminal, = [row for row in env.rows(evidence) if row["kind"] == "transport_finished"]
    assert terminal["body"] == raw.decode()
    assert terminal["reasoning_availability"] == "absent"
    assert flushes == [(True, False)]
