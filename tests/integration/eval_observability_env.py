"""Shared eval-observability fixtures: the evidence root, row readers, the
capture builder and the synthetic model round trip."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from pydantic import BaseModel
from strands import Agent, ModelRetryStrategy, tool
from strands.agent.conversation_manager import SlidingWindowConversationManager
from strands.hooks import (
    BeforeInvocationEvent,
    BeforeModelCallEvent,
    BeforeToolCallEvent,
    HookProvider,
)
from strands.tools.executors import SequentialToolExecutor

import evals.backbone as backbone
from nora.agent import factory
from nora.agent.span_parity import SpanParityHooks
from nora.agent.structured import ask_structured
from nora.domain.errors import PartialReplyError
from nora.subject.eval_evidence import RunEvidence


def tool_agent(*, model, system_prompt, tools, trace_attributes, retry,
               leading_hooks=(), trailing_hooks=()):
    """A plain Strands agent over a generated model: one tool at a time, a short window."""
    return Agent(
        model=model, hooks=[
            *leading_hooks, *factory.replay_hooks(), SpanParityHooks(), *trailing_hooks,
        ],
        name="generated",
        agent_id="generated",
        retry_strategy=ModelRetryStrategy(
            max_attempts=retry.max_attempts, initial_delay=retry.initial_delay,
            max_delay=retry.max_delay,
        ),
        system_prompt=system_prompt, tools=tools,
        conversation_manager=SlidingWindowConversationManager(
            window_size=24, per_turn=True, pin_first=1,
        ),
        tool_executor=SequentialToolExecutor(), session_manager=None, callback_handler=None,
        load_tools_from_directory=False, trace_attributes=trace_attributes,
    )


@pytest.fixture
def evidence_root(tmp_path, monkeypatch):
    root = tmp_path / "evidence"
    monkeypatch.setenv("NORA_EVAL_EXCHANGES", str(root))
    from nora.subject import sandbox

    monkeypatch.setattr(sandbox, "EVAL_HOST_LOCK", tmp_path / "eval.lock")
    return root


def rows(evidence):
    return [json.loads(line) for line in (evidence.path / "events.jsonl").read_text().splitlines()]


def capture(lock_fd):
    backbone._prefill_capture()
    return RunEvidence(run_id="generated-run", metadata={"corpus": "generated"}, lock_fd=lock_fd)


async def model_round_trip(requests, *, sentinel="", rounds=2, reasoning_prefill=False,
                           judge=False, stream_chunks=0):
    @tool
    def next_number(value: int) -> str:
        """Return the next integer.

        Args:
            value: Integer to increment.
        """
        from nora.obs.tracing import record_eval_event
        record_eval_event("nora.proposal.sources", {"body": json.dumps({
            "1": {"text": "generated source"}})})
        return str(value + 1)

    async def respond(request):
        body = json.loads(request.content)
        from nora.subject.eval_evidence import current

        if evidence := current():
            assert any(r["kind"] == "event" and r["name"] == "nora.model.request"
                       and json.loads(r["attributes"]["nora.model.request.body"]) == body
                       for r in rows(evidence))
        requests.append(body)
        assert body["model"] == "generated-model"
        if not judge:
            assert body["tools"][0]["function"]["name"] == "next_number"
        if len(requests) < rounds:
            delta = {"role": "assistant", "reasoning": sentinel, "tool_calls": [
                     {"index": 0, "id": f"call_generated_{len(requests)}",
                     "type": "function", "function": {"name": "next_number",
                                                        "arguments": '{"value":5}'}}]}
            stop = "tool_calls"
        else:
            assert len(requests) == rounds
            if not judge:
                assert any(m.get("role") == "tool" and m.get("content") == "6"
                           for m in body["messages"])
            delta = {"role": "assistant", "content": "6 " + sentinel, "reasoning": sentinel}
            stop = "stop"
        chunks = [
            {"id": "generated", "object": "chat.completion.chunk", "model": "generated-model",
             "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
            {"id": "generated", "object": "chat.completion.chunk", "model": "generated-model",
             "choices": [{"index": 0, "delta": {}, "finish_reason": stop}],
             "usage": {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15,
                       "prompt_tokens_details": {"cached_tokens": 4},
                       "completion_tokens_details": {"reasoning_tokens": 2}}},
        ]
        if stream_chunks and stop == "stop":
            chunks = [{"id": "generated", "object": "chat.completion.chunk",
                       "model": "generated-model", "choices": [{"index": 0,
                       "delta": {"content": f"piece-{i} "}, "finish_reason": None}]}
                      for i in range(stream_chunks)] + chunks
        data = "".join("data: " + json.dumps(c) + "\n\n" for c in chunks) + "data: [DONE]\n\n"
        return httpx.Response(200, headers={"content-type": "text/event-stream",
                                            "x-omniroute-model": "generated-served",
                                            "x-omniroute-provider": "generated-provider"},
                              content=data)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as transport:
        client = factory.create_client(base_url="https://generated.invalid/v1",
                                       api_key="generated-private-auth-value",
                                       http_client=transport)
        model = factory.create_model_provider(model="generated-model", max_tokens=100,
                                              temperature=0, client=client, tool_choice="auto")
        agent = tool_agent(
            model=model, system_prompt=(
                "Judge the generated answer; return a score and reason." if judge
                else "Increment the supplied integer."),
            tools=[] if judge else [next_number],
            trace_attributes={"gen_ai.conversation.id": "generated"},
            retry=factory.build_retry_policy(timeout_seconds=5))
        if reasoning_prefill:
            from nora.agent.reasoning_strip import ReasoningStripWatch
            from nora.obs.metrics import Metrics
            agent.messages.append({"role": "assistant", "content": [
                {"reasoningContent": {"reasoningText": {"text": "Generated carried reasoning"}}},
                {"text": "Generated previous answer"},
            ]})
            agent.hooks.add_hook(ReasoningStripWatch(path="tag", metrics=Metrics()))
        result = await factory.invoke(
            agent, "5 " + sentinel, invocation_state={}, limits=factory.build_limits(
            turns=4, output_tokens=200, total_tokens=1000))
        await client.close()
        assert "6" in str(result)



# Generated wire-protocol drivers shared by the span-parity and observability tests.
def _completion(
    content: str, *, finish: str = "stop", tool_calls: list[dict] | None = None, reasoning: str = ""
) -> httpx.Response:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if reasoning:
        message["reasoning"] = reasoning
    if tool_calls is not None:
        message["tool_calls"] = tool_calls
        message["content"] = None
    return httpx.Response(
        200,
        headers={
            "x-omniroute-model": "generated-served",
            "x-omniroute-provider": "generated-provider",
        },
        json={
            "id": "generated",
            "created": 0,
            "object": "chat.completion",
            "model": "generated-model",
            "choices": [{"index": 0, "finish_reason": finish, "message": message}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15},
        },
    )


async def _invoke_with_responder(respond, *, tools=None, leading_hooks=(), trailing_hooks=()):
    requests = []
    wire_bodies = []

    async def counted(request):
        raw = request.content.decode()
        wire_bodies.append(raw)
        requests.append(json.loads(raw))
        return await respond(request, len(requests))

    async with httpx.AsyncClient(transport=httpx.MockTransport(counted)) as transport:
        client = factory.create_client(
            base_url="https://generated.invalid/v1",
            api_key="generated-private-auth-value",
            http_client=transport,
        )
        client.max_retries = 0
        model = factory.create_model_provider(
            model="generated-model",
            max_tokens=100,
            temperature=0,
            client=client,
            tool_choice="auto",
        )
        model.update_config(stream=False)
        agent = tool_agent(
            model=model,
            system_prompt="Generated task",
            tools=tools or [],
            trace_attributes={},
            retry=factory.build_retry_policy(timeout_seconds=5, initial_delay=0),
            leading_hooks=leading_hooks,
            trailing_hooks=trailing_hooks,
        )
        try:
            result = await factory.invoke(
                agent,
                "Generated input",
                invocation_state={},
                limits=factory.build_limits(turns=4, output_tokens=200, total_tokens=1000),
            )
        except PartialReplyError as exc:
            result = exc
        await client.close()
    return {"result": result, "requests": requests, "wire_bodies": wire_bodies}


async def _tool_round(case: str):
    handler_calls = []
    selected_tools = []

    class ToolProbe(HookProvider):
        def register_hooks(self, registry, **kwargs):
            registry.add_callback(BeforeToolCallEvent, self.probe)

        def probe(self, event):
            selected_tools.append(type(event.selected_tool).__name__)

    @tool
    def fallible(value: int) -> str:
        """Return the next integer.

        Args:
            value: Integer to increment.
        """
        handler_calls.append(value)
        if case == "domain_refusal":
            raise ValueError("generated_domain_refusal")
        return str(value + 1)

    class VetoTool(HookProvider):
        def register_hooks(self, registry, **kwargs):
            registry.add_callback(BeforeToolCallEvent, self.veto)

        def veto(self, event):
            event.cancel_tool = "generated_hook_veto"

    arguments = '{"value":"not-an-integer"}' if case == "arg_validation_refusal" else '{"value":5}'

    async def respond(request, index):
        if index == 1:
            return _completion(
                "",
                finish="tool_calls",
                tool_calls=[
                    {
                        "id": f"generated-{case}",
                        "type": "function",
                        "function": {"name": "fallible", "arguments": arguments},
                    }
                ],
            )
        return _completion("generated final")

    leading = (VetoTool(),) if case == "hook_veto" else ()
    artifact = await _invoke_with_responder(
        respond, tools=[fallible], leading_hooks=leading, trailing_hooks=(ToolProbe(),)
    )
    artifact["handler_calls"] = handler_calls
    artifact["selected_tools"] = selected_tools
    return artifact


async def _structured_stream():
    class GeneratedResult(BaseModel):
        value: int

    requests = []
    wire_bodies = []

    async def respond(request):
        raw = request.content.decode()
        wire_bodies.append(raw)
        body = json.loads(raw)
        requests.append(body)
        if "response_format" in body:
            return _completion('{"value":6}', reasoning="generated structured reasoning")
        delta = {"role": "assistant", "tool_calls": [{
            "index": 0, "id": "generated-schema", "type": "function", "function": {
                "name": body["tools"][0]["function"]["name"], "arguments": '{"value":6}'}}]}
        chunks = [
            {"id": "generated", "object": "chat.completion.chunk", "model": "generated-model",
             "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
            {"id": "generated", "object": "chat.completion.chunk", "model": "generated-model",
             "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
             "usage": {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15}},
        ]
        data = "".join("data: " + json.dumps(chunk) + "\n\n" for chunk in chunks)
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content=data + "data: [DONE]\n\n")

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as transport:
        client = factory.create_client(base_url="https://generated.invalid/v1",
                                       api_key="generated", http_client=transport)
        model = factory.create_model_provider(model="generated-model", max_tokens=100,
                                              temperature=0, client=client, tool_choice="auto")
        result = await ask_structured(
            model=model, prompt="Generated question", schema=GeneratedResult,
            system_prompt="Generated instruction", timeout_seconds=5)
        parsed = [
            event async for event in model.structured_output(
                GeneratedResult, [{"role": "user", "content": [{"text": "Generated parse"}]}])
        ]
        assert parsed[-1]["output"].value == 6
        await client.close()
    return {"requests": requests, "wire_bodies": wire_bodies, "result": result}


async def _raw_completion():
    from nora.app.raw_clients import _StructuredCompletionClient

    requests = []
    wire_bodies = []

    async def respond(request):
        raw = request.content.decode()
        wire_bodies.append(raw)
        requests.append(json.loads(raw))
        return _completion('{"admit":true}', reasoning="generated raw reasoning")

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as transport:
        client = factory.create_client(base_url="https://generated.invalid/v1",
                                       api_key="generated", http_client=transport)
        raw = _StructuredCompletionClient(
            client=client, model="generated-model", max_tokens=100, temperature=0,
            timeout_seconds=5, reasoning_effort="none")
        result = await raw.complete(system="Generated system", prompt="Generated prompt")
        await client.close()
    return {"result": result, "requests": requests, "wire_bodies": wire_bodies}


async def _predispatch_cancel():
    class DenyModel(HookProvider):
        def register_hooks(self, registry, **kwargs):
            registry.add_callback(BeforeModelCallEvent, self.deny)

        def deny(self, event):
            event.cancel = "generated_policy_denial"

    async def respond(request, index):
        raise AssertionError("a denied pass must never reach the transport")

    return await _invoke_with_responder(respond, leading_hooks=(DenyModel(),))


class CancelChildSecondPass(HookProvider):
    def __init__(self):
        self.calls = 0

    def register_hooks(self, registry, **kwargs):
        registry.add_callback(BeforeModelCallEvent, self.before_model)

    def before_model(self, event):
        self.calls += 1
        if self.calls == 2:
            event.cancel = "generated_nested_cancel"

class CancelSecondInvocation(HookProvider):
    def __init__(self):
        self.invocations = 0

    def register_hooks(self, registry, **kwargs):
        registry.add_callback(BeforeInvocationEvent, self.before_invocation)
        registry.add_callback(BeforeModelCallEvent, self.before_model)

    def before_invocation(self, event):
        self.invocations += 1

    def before_model(self, event):
        if self.invocations == 2:
            event.cancel = "generated_reused_cancel"

class VetoBlocked(HookProvider):
    def register_hooks(self, registry, **kwargs):
        registry.add_callback(BeforeToolCallEvent, self.before_tool)

    def before_tool(self, event):
        if event.tool_use.get("name") == "blocked":
            event.cancel_tool = "generated_adverse_veto"




async def _adverse_nested_or_reused(nested):
    """The nested/reused fixture with a retry, a nested cancellation and a veto."""
    requests = []
    blocked_calls = []
    limits = factory.build_limits(turns=6, output_tokens=200, total_tokens=1000)
    successes = 0
    throttled = False

    async def respond(request):
        nonlocal successes, throttled
        body = json.loads(request.content)
        requests.append(body)
        if not throttled:
            throttled = True
            return httpx.Response(429, json={
                "error": {"message": "generated throttle", "type": "rate_limit_error"}
            })
        successes += 1
        index = successes
        if nested:
            if index in {1, 4}:
                name = "run_child" if index == 1 else "blocked"
                message = {"role": "assistant", "content": "parent tool preamble", "tool_calls": [{
                    "id": f"generated-adverse-{index}", "type": "function", "function": {
                        "name": name, "arguments": "{}"}}]}
                finish = "tool_calls"
            elif index == 2:
                message = {"role": "assistant", "content": "child tool preamble", "tool_calls": [{
                    "id": "generated-child-finish", "type": "function", "function": {
                        "name": "child_finish", "arguments": "{}"}}]}
                finish = "tool_calls"
            else:
                output = "tool raw answer" if index == 3 else "parent answer"
                message = {"role": "assistant", "content": output}
                finish = "stop"
        else:
            if index == 1:
                message = {"role": "assistant", "content": "tool preamble", "tool_calls": [{
                    "id": "generated-adverse-veto", "type": "function", "function": {
                        "name": "blocked", "arguments": "{}"}}]}
                finish = "tool_calls"
            else:
                message = {"role": "assistant", "content": "answer 1"}
                finish = "stop"
        return httpx.Response(200, json={"id": "generated", "created": 0,
            "object": "chat.completion", "model": "generated-model", "choices": [{
                "index": 0, "finish_reason": finish, "message": message}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15}})

    @tool
    def blocked() -> str:
        """A tool the adverse fixture vetoes."""
        blocked_calls.append("executed")
        return "blocked handler executed"

    @tool
    def child_finish() -> str:
        """Finish the nested child task."""
        return "generated child finished"

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as transport:
        client = factory.create_client(base_url="https://generated.invalid/v1",
                                       api_key="generated", http_client=transport)
        client.max_retries = 0
        model = factory.create_model_provider(model="generated-model", max_tokens=100,
                                              temperature=0, client=client, tool_choice="auto")
        model.update_config(stream=False)

        def agent(tools, leading_hooks=()):
            return tool_agent(model=model, system_prompt="Generated task",
                              tools=tools, trace_attributes={},
                              retry=factory.build_retry_policy(timeout_seconds=5, initial_delay=0),
                              leading_hooks=leading_hooks)

        if nested:
            child = agent([child_finish], leading_hooks=(CancelChildSecondPass(),))

            @tool
            async def run_child() -> str:
                """Run the generated child task."""
                result = await factory.invoke(
                    child, "child input", invocation_state={}, limits=limits
                )
                async for _ in model.stream(
                        messages=[{"role": "user", "content": [{"text": "raw input"}]}]):
                    pass
                return str(result)

            outer = agent([run_child, blocked], leading_hooks=(VetoBlocked(),))
            await factory.invoke(outer, "outer input", invocation_state={}, limits=limits)
        else:
            outer = agent([blocked], leading_hooks=(VetoBlocked(), CancelSecondInvocation()))
            await factory.invoke(outer, "first input", invocation_state={}, limits=limits)
            await factory.invoke(outer, "second input", invocation_state={}, limits=limits)
        await client.close()
    assert blocked_calls == []
    return requests




async def nested_or_reused(nested, adverse=False):
    """Exercise real SDK invocations against a sequenced local protocol."""
    if adverse:
        return await _adverse_nested_or_reused(nested)
    requests = []
    limits = factory.build_limits(turns=4, output_tokens=200, total_tokens=1000)
    async def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        index = len(requests)
        if nested and index == 1:
            message = {"role": "assistant", "content": "parent tool preamble", "tool_calls": [{
                "id": "generated-nested", "type": "function", "function": {
                    "name": "run_child", "arguments": "{}"}}]}
            finish = "tool_calls"
        else:
            output = ("child answer" if nested and index == 2 else
                      "tool raw answer" if nested and index == 3 else
                      "parent answer" if nested else f"answer {index}")
            message = {"role": "assistant", "content": output}
            finish = "stop"
        assert index <= (4 if nested else 2)
        return httpx.Response(200, json={"id": "generated", "created": 0,
            "object": "chat.completion", "model": "generated-model", "choices": [{
                "index": 0, "finish_reason": finish, "message": message}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as transport:
        client = factory.create_client(base_url="https://generated.invalid/v1",
                                       api_key="generated", http_client=transport)
        model = factory.create_model_provider(model="generated-model", max_tokens=100,
                                              temperature=0, client=client, tool_choice="auto")
        model.update_config(stream=False)
        def agent(tools):
            return tool_agent(model=model, system_prompt="Generated task",
                                               tools=tools, trace_attributes={},
                                               retry=factory.build_retry_policy(timeout_seconds=5))
        child = agent([])
        @tool
        async def run_child() -> str:
            """Run the generated child task."""
            result = await factory.invoke(
                    child, "child input", invocation_state={}, limits=limits
                )
            async for _ in model.stream(
                    messages=[{"role": "user", "content": [{"text": "raw input"}]}]):
                pass
            return str(result)
        outer = agent([run_child] if nested else [])
        for prompt in (["outer input"] if nested else ["first input", "second input"]):
            await factory.invoke(outer, prompt, invocation_state={}, limits=limits)
        await client.close()
    return requests


class SplitModelBody(httpx.AsyncByteStream):
    """A generated SSE response whose packets cut through event boundaries."""

    def __init__(self, *parts, error=None):
        self.parts = parts
        self.error = error
        self.closed = False

    async def __aiter__(self):
        for packet in self.parts:
            middle = len(packet) // 2
            yield packet[:middle]
            yield packet[middle:]
        if self.error is not None:
            raise self.error

    async def aclose(self):
        self.closed = True


def model_sse(content, *, finish=None):
    payload = {"id": "generated", "model": "generated-model", "created": 0,
               "object": "chat.completion.chunk", "choices": [{"index": 0,
                   "delta": {"role": "assistant", "content": content},
                   "finish_reason": finish}]}
    if finish:
        payload["usage"] = {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15}
    return b"data: " + json.dumps(payload).encode() + b"\n\n"


async def consume_split_body_under_tool():
    from opentelemetry import trace

    from nora.agent.telemetry import end_raw_model_span, start_raw_model_span
    from nora.subject.sandbox import eval_host_lock

    wire = SplitModelBody(model_sse("first "), model_sse("second", finish="stop"),
                          b"data: [DONE]\n\n")
    requests = []

    def respond(request):
        requests.append(request.content.decode())
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=wire)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as transport:
        with eval_host_lock() as fd:
            evidence = capture(fd)
            with evidence.capture(trace.get_tracer_provider()):
                client = factory.create_client(base_url="https://generated.invalid/v1",
                                               api_key="generated", http_client=transport)
                owner = start_raw_model_span(model_id="generated-model", messages=[])
                with trace.use_span(owner, end_on_exit=False):
                    stream = await client.chat.completions.create(
                        model="generated-model", messages=[], stream=True)
                with trace.get_tracer(__name__).start_as_current_span("execute_tool generated"):
                    chunks = [chunk async for chunk in stream]
                    await stream.aclose()
                assert owner.is_recording()
                end_raw_model_span(span=owner, content="first second", finish_reason="stop")
        await client.close()
    return evidence, wire, requests, chunks


async def sdk_owned_identity():
    from nora.agent.punctuation import DashFreeOpenAIModel
    from nora.agent.replay_capture import served_identities

    def respond(request):
        return _completion("generated direct answer")

    transport = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    provider = DashFreeOpenAIModel(
        model_id="generated-model", params={"max_tokens": 10, "stream": False},
        client_args={"base_url": "https://generated.invalid/v1", "api_key": "generated",
                     "http_client": transport})
    with served_identities() as identities:
        result = [e async for e in provider.stream(
            [{"role": "user", "content": [{"text": "Generated identity observation"}]}])]
    return identities, result



def unbuffered_response(http, content: str):
    class Body(http.AsyncByteStream):
        async def __aiter__(self):
            yield content.encode()

    return http.Response(200, headers={"content-type": "application/json"}, stream=Body())
