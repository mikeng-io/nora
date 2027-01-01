"""Qwen3.8-Omni-Flash-Realtime's messages as the call reads and sends them, over a local server that
speaks as QwenCloud does. Shapes as seen on the real service; contents generated."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import aiohttp
import pytest
from aiohttp import web

from nora.calls.adapters.qwen import QwenOmniRealtime, qwen_realtime_address, read
from nora.calls.domain.speech import (
    Interrupted,
    NoraSaid,
    NoraSound,
    PersonSaid,
    PersonSpeaking,
    SpeechUnavailableError,
    Tool,
    ToolAsked,
    TurnOver,
    Used,
)

SOUND = base64.b64encode(b"\1\2").decode()


@pytest.mark.parametrize(("location", "model", "expected"), [
    ("ap-southeast-1", "qwen3.8-omni-flash-realtime",
     "wss://ap-southeast-1.maas.qwencloudapi.com/api-ws/v1/realtime"
     "?model=qwen3.8-omni-flash-realtime"),
    ("cn-beijing", "qwen/special model",
     "wss://cn-beijing.maas.qwencloudapi.com/api-ws/v1/realtime?model=qwen%2Fspecial%20model"),
])
def test_qwen_realtime_address_formats_region_and_encodes_model(location, model, expected) -> None:
    assert qwen_realtime_address(location, model) == expected


@pytest.mark.parametrize(("message", "events"), [
    ({"type": "input_audio_buffer.speech_started"}, [PersonSpeaking(on=True)]),
    ({"type": "input_audio_buffer.speech_stopped"}, [PersonSpeaking(on=False)]),
    ({"type": "conversation.item.input_audio_transcription.completed", "transcript": "喂你好"},
     [PersonSaid("喂你好")]),
    ({"type": "response.audio.delta", "delta": SOUND}, [NoraSound(b"\1\2")]),
    ({"type": "response.audio_transcript.delta", "delta": "你好呀"}, [NoraSaid("你好呀")]),
    ({"type": "response.function_call_arguments.done", "call_id": "c1", "name": "graph_search",
      "arguments": '{"query": "supper"}'},
     [ToolAsked("c1", "graph_search", {"query": "supper"})]),
    ({"type": "response.function_call_arguments.done", "call_id": "c2", "name": "look",
      "arguments": "not-json"},
     [ToolAsked("c2", "look", {})]),
    ({"type": "response.done", "response": {
        "status": "completed",
        "usage": {
            "input_tokens_details": {
                "audio_tokens": 5, "text_tokens": 7, "video_tokens": 12, "cached_tokens": 99},
            "output_tokens_details": {"audio_tokens": 3, "text_tokens": 2}}}},
     [TurnOver(),
      Used({"in_audio": 5, "in_text": 7, "in_video": 12, "out_audio": 3, "out_text": 2})]),
    ({"type": "response.done", "response": {"status": "cancelled"}}, [Interrupted(), TurnOver()]),
    ({"type": "session.created"}, []),
    ({"type": "response.audio.done"}, []),
    ({"type": "conversation.item.input_audio_transcription.delta", "delta": "partial"}, []),
])
def test_a_message_says_these_things_in_this_order(message, events) -> None:
    assert read(message) == events


_OVER = {"type": "response.done", "response": {"status": "completed"}}


@asynccontextmanager
async def _service(
    monkeypatch: pytest.MonkeyPatch,
    *,
    refuses: str = "",
    says: tuple[Any, ...] = (_OVER,),
    hold_done: asyncio.Event | None = None,
) -> AsyncIterator[tuple[QwenOmniRealtime, list[Any], list[str]]]:
    """A local WebSocket speaking QwenCloud Realtime's framing and single-active-response rule."""
    came: list[Any] = []
    refused: list[str] = []

    async def live(request: web.Request) -> web.StreamResponse:
        came.append(request.headers["Authorization"])
        line = web.WebSocketResponse()
        await line.prepare(request)
        await line.send_json({"type": "session.created"})
        came.append(json.loads(await line.receive_str()))
        if refuses == "close":
            await line.close(code=1007, message=b"planted words of the instructions")
            return line
        if refuses == "error":
            await line.send_json({
                "type": "error",
                "error": {
                    "code": "invalid_request",
                    "message": "planted words of the instructions",
                },
            })
            await line.close()
            return line
        await line.send_json({"type": "session.updated"})
        active = False
        pending_done: asyncio.Task[None] | None = None

        async def finish_response(events_to_send: tuple[Any, ...]) -> None:
            nonlocal active
            for each in events_to_send:
                if each.get("type") == "response.done" and hold_done is not None:
                    await hold_done.wait()
                await line.send_json(each)
                if each.get("type") == "response.done":
                    active = False

        async for message in line:
            parsed = json.loads(message.data)
            came.append(parsed)
            kind = parsed.get("type")
            if kind == "response.create":
                if active:
                    refused.append("conversation_already_has_active_response")
                    await line.send_json({
                        "type": "error",
                        "error": {"code": "conversation_already_has_active_response"},
                    })
                    continue
                active = True
                await line.send_json({"type": "response.created"})
                await line.send_json(_OVER)
                active = False
            elif kind in ("input_audio_buffer.append", "input_image_buffer.append"):
                active = True
                await line.send_json({"type": "response.created"})
                pending_done = asyncio.create_task(finish_response(says))
        if pending_done is not None:
            pending_done.cancel()
        return line

    app = web.Application()
    app.router.add_get("/realtime", live)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = runner.addresses[0][1]
    monkeypatch.setattr(
        "nora.calls.adapters.qwen.qwen_realtime_address",
        lambda *_: f"http://127.0.0.1:{port}/realtime?model=qwen3.8-omni-flash-realtime",
    )
    async with aiohttp.ClientSession() as session:
        yield QwenOmniRealtime(
            session=session, api_key="generated-qwen-key", location="ap-southeast-1",
            model="qwen3.8-omni-flash-realtime", voice="Kiki",
        ), came, refused
    await runner.cleanup()


async def test_a_line_is_set_up_and_carries_sound_pictures_and_words(monkeypatch) -> None:
    tool = Tool("graph_search", "Look.", {"type": "object"})
    async with (
        _service(monkeypatch) as (qwen, came, refused),
        asyncio.timeout(10),
        qwen.connect("Be brief.", [tool]) as line,
    ):
        events = line.events()
        # A picture before any audio frame is dropped rather than tripping Qwen's ordering rule.
        await line.see(b"too-early")
        await line.hear(b"\1\2")
        assert await anext(events) == TurnOver()
        await line.see(b"jpeg")
        assert await anext(events) == TurnOver()
        # Oversized images past Qwen's 256 KiB base64 ceiling are skipped safely.
        await line.see(b"x" * 200_000)
        await line.tell("(camera)", answer=False)
        await line.tell("hi", answer=True)
        assert await anext(events) == TurnOver()
    assert refused == []
    authorization, setup = came[0], came[1]
    assert authorization == "Bearer generated-qwen-key"
    assert setup["type"] == "session.update"
    session = setup["session"]
    assert session["instructions"] == "Be brief."
    assert session["voice"] == "Kiki"
    assert session["audio"]["output"]["voice"] == "Kiki"
    assert [one["name"] for one in session["tools"]] == ["graph_search"]
    sent_types = [m["type"] for m in came[2:]]
    assert sent_types == [
        "input_audio_buffer.append",
        "input_image_buffer.append",
        "conversation.item.create",
        "conversation.item.create",
        "response.create",
    ]
    assert came[2]["audio"] == SOUND
    assert came[3]["image"] == base64.b64encode(b"jpeg").decode()


def _asks(*names: str) -> tuple[dict[str, Any], ...]:
    return tuple(
        {"type": "response.function_call_arguments.done", "call_id": name,
         "name": "look", "arguments": "{}"}
        for name in names
    )


async def test_tools_answered_before_response_done_batch_and_wait_for_close(monkeypatch) -> None:
    """Two tool calls answered immediately before `response.done` wait until the response closes
    and send both outputs before one accepted `response.create`."""
    hold_done = asyncio.Event()
    says = (*_asks("c1", "c2"), _OVER)
    async with (
        _service(monkeypatch, says=says, hold_done=hold_done) as (qwen, came, refused),
        asyncio.timeout(10),
        qwen.connect("Be brief.", []) as line,
    ):
        events = line.events()
        await line.hear(b"\1\2")
        first = await anext(events)
        assert isinstance(first, ToolAsked)
        await line.give(first, "one")
        second = await anext(events)
        assert isinstance(second, ToolAsked)
        await line.give(second, "two")
        # Neither tool output nor response.create has been sent while the response is still open.
        assert not [m for m in came[2:] if m.get("type") == "response.create"]
        hold_done.set()
        assert await anext(events) == TurnOver()  # first turn closed and flushed batched outputs
        assert await anext(events) == TurnOver()  # server answered the single response.create
    assert refused == []
    outputs = [
        m["item"] for m in came[2:]
        if m.get("type") == "conversation.item.create"
        and (m.get("item") or {}).get("type") == "function_call_output"
    ]
    creates = [m for m in came[2:] if m.get("type") == "response.create"]
    assert outputs == [
        {"type": "function_call_output", "call_id": "c1", "output": "one"},
        {"type": "function_call_output", "call_id": "c2", "output": "two"},
    ]
    assert len(creates) == 1


async def test_tell_with_answer_queues_while_a_response_is_active(monkeypatch) -> None:
    """`tell(answer=True)` during an open response waits for `response.done` first."""
    hold_done = asyncio.Event()
    says = ({"type": "response.audio_transcript.delta", "delta": "hi"}, _OVER)
    async with (
        _service(monkeypatch, says=says, hold_done=hold_done) as (qwen, came, refused),
        asyncio.timeout(10),
        qwen.connect("Be brief.", []) as line,
    ):
        events = line.events()
        await line.hear(b"\1\2")
        assert await anext(events) == NoraSaid("hi")
        await line.tell("(answer) done", answer=True)
        assert not [m for m in came[2:] if m.get("type") == "response.create"]
        hold_done.set()
        assert await anext(events) == TurnOver()
        assert await anext(events) == TurnOver()
    assert refused == []
    assert len([m for m in came[2:] if m.get("type") == "response.create"]) == 1


async def test_failed_response_and_transcription_log_codes_without_message_text(
    monkeypatch, caplog: pytest.LogCaptureFixture,
) -> None:
    says = (
        {"type": "conversation.item.input_audio_transcription.failed",
         "error": {"code": "asr_timeout", "message": "planted user speech"}},
        {"type": "response.done", "response": {
            "status": "failed",
            "status_details": {"error": {"code": "rate_limit", "message": "planted prompt text"}}}},
    )
    async with (
        _service(monkeypatch, says=says) as (qwen, _came, _refused),
        asyncio.timeout(10),
        qwen.connect("Be brief.", []) as line,
    ):
        events = line.events()
        await line.hear(b"\1\2")
        assert await anext(events) == TurnOver()
    assert "asr_timeout" in caplog.text and "rate_limit" in caplog.text
    assert "planted" not in caplog.text


@pytest.mark.parametrize(("refuses", "logged"), [("close", "1007"), ("error", "invalid_request")])
async def test_a_refused_setup_is_unavailable_and_its_reason_is_not_logged(
    monkeypatch, caplog, refuses: str, logged: str,
) -> None:
    async with _service(monkeypatch, refuses=refuses) as (qwen, _came, _refused):
        with pytest.raises(SpeechUnavailableError):
            async with qwen.connect("Be brief.", []):
                pass
    assert logged in caplog.text and "planted" not in caplog.text
