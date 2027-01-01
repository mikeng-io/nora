"""`SpeechModel` has two implementations (`GeminiLive` and `QwenOmniRealtime`), so both pass one
contract suite proving the shared port promises."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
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


class _FakeToken:
    project_id = "generated-project"

    async def access_token(self, **_: Any) -> str:
        return "generated-token"


@asynccontextmanager
async def _gemini_fixture(
    monkeypatch: pytest.MonkeyPatch, *, refuses: bool = False, asks: tuple[str, ...] = (),
) -> AsyncIterator[tuple[SpeechModel, list[Any]]]:
    came: list[Any] = []

    async def live(request: web.Request) -> web.StreamResponse:
        line = web.WebSocketResponse()
        await line.prepare(request)
        came.append(json.loads(await line.receive_str()))
        if refuses:
            await line.close(code=1007, message=b"planted secret instructions")
            return line
        await line.send_json({"setupComplete": {}})
        asked = False
        async for message in line:
            parsed = json.loads(message.data)
            came.append(parsed)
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
        ), came
    await runner.cleanup()


@asynccontextmanager
async def _qwen_fixture(
    monkeypatch: pytest.MonkeyPatch, *, refuses: bool = False, asks: tuple[str, ...] = (),
) -> AsyncIterator[tuple[SpeechModel, list[Any]]]:
    came: list[Any] = []

    async def live(request: web.Request) -> web.StreamResponse:
        line = web.WebSocketResponse()
        await line.prepare(request)
        await line.send_json({"type": "session.created"})
        came.append(json.loads(await line.receive_str()))
        if refuses:
            await line.close(code=1007, message=b"planted secret instructions")
            return line
        await line.send_json({"type": "session.updated"})
        asked = False
        async for message in line:
            parsed = json.loads(message.data)
            came.append(parsed)
            if parsed.get("type") in (
                "input_audio_buffer.append",
                "input_image_buffer.append",
                "response.create",
            ):
                if asks and not asked:
                    asked = True
                    for cid in asks:
                        await line.send_json({
                            "type": "response.function_call_arguments.done",
                            "call_id": cid, "name": "look", "arguments": "{}",
                        })
                await line.send_json({"type": "response.done", "response": {"status": "completed"}})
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
        ), came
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
        make_speech_model() as (model, came),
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
    assert len(came) >= 4


async def test_speech_model_batches_answers_for_one_tool_turn(make_speech_model) -> None:
    async with (
        make_speech_model(asks=("t1", "t2")) as (model, came),
        asyncio.timeout(10),
        model.connect("Be brief.", []) as line,
    ):
        events = line.events()
        await line.hear(b"\1\2")
        first, second, over = [await anext(events) for _ in range(3)]
        assert isinstance(first, ToolAsked) and isinstance(second, ToolAsked)
        assert over == TurnOver()
        before = len(came)
        await line.give(second, "two")
        assert len(came) == before  # waits for all tool outputs of the turn
        await line.give(first, "one")
        assert await anext(events) == TurnOver()
        assert len(came) > before


async def test_speech_model_refusal_raises_unavailable_without_logging_instructions(
    make_speech_model, caplog: pytest.LogCaptureFixture,
) -> None:
    async with make_speech_model(refuses=True) as (model, _came):
        with pytest.raises(SpeechUnavailableError):
            async with model.connect("Be brief.", []):
                pass
    assert "planted" not in caplog.text
