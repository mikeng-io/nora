"""Shared eval-observability fixtures: the evidence root, row readers, the
capture builder and the synthetic model round trip."""

from __future__ import annotations

import json

import httpx
import pytest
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
