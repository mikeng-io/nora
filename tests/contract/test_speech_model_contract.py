"""`SpeechModel` has two implementations (`GeminiLive` and `QwenOmniRealtime`), so both pass one
contract suite proving the shared port promises."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import aiohttp
import pytest
from aiohttp import web

from nora.calls.adapters.gemini import GeminiLive
from nora.calls.adapters.qwen import QwenOmniRealtime
from nora.calls.domain.speech import (
    SpeechModel,
    SpeechUnavailableError,
    Tool,
    ToolAsked,
    TurnOver,
)


@dataclass
class _Observed:
    came: list[Any] = field(default_factory=list)
    tool_dispatches: list[list[str]] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)


class _FakeToken:
    project_id = "generated-project"

    async def access_token(self, **_: Any) -> str:
        return "generated-token"


@asynccontextmanager
async def _gemini_fixture(
    monkeypatch: pytest.MonkeyPatch, *, refuses: bool = False, asks: tuple[str, ...] = (),
) -> AsyncIterator[tuple[SpeechModel, _Observed]]:
    obs = _Observed()

    async def live(request: web.Request) -> web.StreamResponse:
        line = web.WebSocketResponse()
        await line.prepare(request)
        obs.came.append(json.loads(await line.receive_str()))
        if refuses:
            await line.close(code=1007, message=b"planted secret instructions")
            return line
        await line.send_json({"setupComplete": {}})
        asked = False
        async for message in line:
            parsed = json.loads(message.data)
            obs.came.append(parsed)
            if "toolResponse" in parsed:
                ids = [r["id"] for r in parsed["toolResponse"]["functionResponses"]]
                obs.tool_dispatches.append(ids)
            if asks and not asked:
                asked = True
                await line.send_json({"toolCall": {"functionCalls": [
                    {"id": cid, "name": "look", "args": {}} for cid in asks]}})
            await line.send_json({"serverContent": {"turnComplete": True}})
        return line

    app = web.Application()
    app.router.add_get("/live", live)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    port = runner.addresses[0][1]
    monkeypatch.setattr("nora.calls.adapters.gemini.vertex_live_address",
                        lambda *_: (f"http://127.0.0.1:{port}/live", "models/generated"))
    async with aiohttp.ClientSession() as session:
        yield GeminiLive(
            session=session, credentials=_FakeToken(), project="generated-project",
            location="asia-south1", model="generated", voice="Aoede", language="yue-HK",
        ), obs
    await runner.cleanup()


@asynccontextmanager
async def _qwen_fixture(
    monkeypatch: pytest.MonkeyPatch, *, refuses: bool = False, asks: tuple[str, ...] = (),
) -> AsyncIterator[tuple[SpeechModel, _Observed]]:
    obs = _Observed()

    async def live(request: web.Request) -> web.StreamResponse:
        line = web.WebSocketResponse()
        await line.prepare(request)
        await line.send_json({"type": "session.created"})
        obs.came.append(json.loads(await line.receive_str()))
        if refuses:
            await line.close(code=1007, message=b"planted secret instructions")
            return line
        await line.send_json({"type": "session.updated"})
        asked = False
        active = False
        pending_outputs: list[str] = []
        async for message in line:
            parsed = json.loads(message.data)
            obs.came.append(parsed)
            kind = parsed.get("type")
            if kind == "conversation.item.create":
                item = parsed.get("item") or {}
                if item.get("type") == "function_call_output":
                    pending_outputs.append(str(item["call_id"]))
            elif kind == "response.create":
                if active:
                    obs.refused.append("conversation_already_has_active_response")
                    await line.send_json({
                        "type": "error",
                        "error": {"code": "conversation_already_has_active_response"},
                    })
                    continue
                if pending_outputs:
                    obs.tool_dispatches.append(list(pending_outputs))
                    pending_outputs.clear()
                active = True
                await line.send_json({"type": "response.created"})
                await line.send_json({"type": "response.done", "response": {"status": "completed"}})
                active = False
            elif kind in ("input_audio_buffer.append", "input_image_buffer.append"):
                active = True
                await line.send_json({"type": "response.created"})
                if asks and not asked:
                    asked = True
                    for cid in asks:
                        await line.send_json({
                            "type": "response.function_call_arguments.done",
                            "call_id": cid, "name": "look", "arguments": "{}",
                        })
                await line.send_json({"type": "response.done", "response": {"status": "completed"}})
                active = False
        return line

    app = web.Application()
    app.router.add_get("/realtime", live)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    port = runner.addresses[0][1]
    monkeypatch.setattr("nora.calls.adapters.qwen.qwen_realtime_address",
                        lambda *_: f"http://127.0.0.1:{port}/realtime?model=generated")
    async with aiohttp.ClientSession() as session:
        yield QwenOmniRealtime(
            session=session, api_key="generated-key", location="ap-southeast-1",
            model="generated", voice="Kiki",
        ), obs
    await runner.cleanup()


@pytest.fixture(params=["gemini", "qwen"])
def make_speech_model(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    if request.param == "gemini":
        return lambda *, refuses=False, asks=(): _gemini_fixture(
            monkeypatch, refuses=refuses, asks=asks)
    return lambda *, refuses=False, asks=(): _qwen_fixture(
        monkeypatch, refuses=refuses, asks=asks)


async def test_speech_model_carries_audio_picture_and_text(make_speech_model) -> None:
    tool = Tool("graph_search", "Look.", {"type": "object"})
    async with (
        make_speech_model() as (model, obs),
        asyncio.timeout(10),
        model.connect("Be brief.", [tool]) as line,
    ):
        events = line.events()
        await line.hear(b"\1\2")
        assert await anext(events) == TurnOver()
        await line.see(b"jpeg")
        assert await anext(events) == TurnOver()
        await line.tell("hello", answer=True)
        assert await anext(events) == TurnOver()
    assert obs.refused == []
    assert len(obs.came) >= 4


async def test_speech_model_batches_answers_for_one_tool_turn(make_speech_model) -> None:
    """Every tool call from one turn is dispatched to the server in a single batch, never split."""
    async with (
        make_speech_model(asks=("t1", "t2")) as (model, obs),
        asyncio.timeout(10),
        model.connect("Be brief.", []) as line,
    ):
        events = line.events()
        await line.hear(b"\1\2")
        first, second, over = [await anext(events) for _ in range(3)]
        assert isinstance(first, ToolAsked) and isinstance(second, ToolAsked)
        assert over == TurnOver()
        await line.give(second, "two")
        await line.give(first, "one")
        assert await anext(events) == TurnOver()
    assert obs.refused == []
    assert obs.tool_dispatches == [["t1", "t2"]]


async def test_speech_model_refusal_raises_unavailable_without_logging_instructions(
    make_speech_model, caplog: pytest.LogCaptureFixture,
) -> None:
    async with make_speech_model(refuses=True) as (model, _obs):
        with pytest.raises(SpeechUnavailableError):
            async with model.connect("Be brief.", []):
                pass
    assert "planted" not in caplog.text
