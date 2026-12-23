"""A tool call is heard as it begins, and hearing it changes nothing that passes between the agent
loop and the provider, over the model class she is run on and a faked HTTP stream."""

from __future__ import annotations

import json
from typing import Any

import pytest
from aiohttp import web

from nora.agent import factory

TOOLS: list[Any] = [
    {"name": name, "description": "generated", "inputSchema": {"json": {"type": "object"}}}
    for name in ("web_search", "message_send")]
DELTAS: list[tuple[dict[str, Any] | None, str | None]] = [
    ({"role": "assistant", "reasoning": "generated thought"}, None),
    (None, None),  # a chunk with no choice, as gateways send to keep a stream open
    ({"content": "generated prose"}, None),
    ({"tool_calls": [{"index": 0, "id": "a", "type": "function",
                      "function": {"name": "web_search", "arguments": ""}}]}, None),
    ({"tool_calls": [{"index": 0, "function": {"arguments": '{"query": "x"}'}}]}, None),
    ({"tool_calls": [{"index": 1, "id": "b", "type": "function",
                      "function": {"name": "message_send", "arguments": '{"text": '}}]}, None),
    ({"tool_calls": [{"index": 1, "function": {"name": "message_send",
                                               "arguments": '"y"}'}}]}, None),
    ({}, "tool_calls"),
]


@pytest.fixture
async def provider(aiohttp_server: Any) -> Any:
    """Streams what `heard` is to hear, through her model class; the request and every event."""
    asked: list[bytes] = []

    async def respond(request: web.Request) -> web.StreamResponse:
        asked.append(await request.read())
        response = web.StreamResponse(headers={"content-type": "text/event-stream"})
        await response.prepare(request)
        for delta, finish in DELTAS:
            choices = [] if delta is None else [
                {"index": 0, "delta": delta, "finish_reason": finish}]
            await _write(response, {"choices": choices})
        await _write(response, {"choices": [], "usage": {
            "prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7}})
        await response.write(b"data: [DONE]\n\n")
        return response

    app = web.Application()
    app.router.add_post("/v1/chat/completions", respond)
    client = factory.connect(address=str((await aiohttp_server(app)).make_url("/v1")),
                             api_key="generated", timeout_seconds=30)
    source = factory.ModelSource(client=client, spec=factory.ModelSpec(
        model="m", max_tokens=100, temperature=0))

    async def run(heard: Any) -> tuple[bytes, list[Any]]:
        model: Any = source.create()
        model.on_tool_begun = heard
        messages: Any = [{"role": "user", "content": [{"text": "generated question"}]}]
        events = [event async for event in model.stream(messages, TOOLS, "generated rules")]
        return asked.pop(), events

    yield run
    await client.close()


async def _write(response: web.StreamResponse, body: dict[str, Any]) -> None:
    await response.write(b"data: " + json.dumps({
        "id": "generated", "object": "chat.completion.chunk", "created": 1, "model": "m", **body,
    }).encode() + b"\n\n")


async def test_each_call_is_heard_once_and_nothing_that_passes_is_changed(provider: Any) -> None:
    heard: list[str] = []
    unheard = await provider(None)

    assert await provider(heard.append) == unheard
    assert heard == ["web_search", "message_send"]
    assert any("metadata" in event for event in unheard[1]), "read on to the usage after the end"


async def test_a_fault_in_hearing_is_logged_by_its_type_and_never_reaches_the_turn(
    provider: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    def fails(tool: str) -> None:
        raise LookupError(f"generated secret about {tool}")

    assert await provider(fails) == await provider(None)
    assert caplog.text.count("a tool call's beginning was not heard: LookupError") == 1
    assert "generated secret" not in caplog.text


async def test_a_turn_that_tells_no_steps_is_given_the_shared_client_itself() -> None:
    client: Any = factory.connect(address="http://127.0.0.1:9/v1", api_key="generated",
                                  timeout_seconds=1)
    model: Any = factory.ModelSource(client=client, spec=factory.ModelSpec(
        model="m", max_tokens=100, temperature=0)).create()

    async with model._get_client() as unheard:
        assert unheard is client
    model.on_tool_begun = [].append
    async with model._get_client() as heard:
        assert heard is not client
    await client.close()
