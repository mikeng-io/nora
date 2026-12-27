"""Gemini Live's messages as the call reads and sends them, over a local server that speaks as it
does. Shapes as seen on the real service; contents generated."""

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

from nora.calls.adapters.gemini import GeminiLive, read
from nora.calls.domain.speech import (
    Interrupted,
    NoraSaid,
    NoraSound,
    PersonSaid,
    PersonSpeaking,
    SpeechUnavailableError,
    Tool,
    ToolAsked,
    ToolsDropped,
    TurnOver,
    Used,
)

SOUND = base64.b64encode(b"\1\2").decode()


@pytest.mark.parametrize(("message", "events"), [
    ({"voiceActivity": {"type": "ACTIVITY_START"}}, [PersonSpeaking(on=True)]),
    ({"voiceActivity": {"type": "ACTIVITY_END"}}, [PersonSpeaking(on=False)]),
    ({"serverContent": {"interrupted": True, "inputTranscription": {"text": "wait"}}},
     [Interrupted(), PersonSaid("wait")]),
    ({"serverContent": {"modelTurn": {"parts": [{"inlineData": {"data": SOUND}}, {"text": "x"}]},
                        "outputTranscription": {"text": "hello"}, "turnComplete": True}},
     [NoraSound(b"\1\2"), NoraSaid("hello"), TurnOver()]),
    ({"toolCall": {"functionCalls": [{"id": "f1", "name": "graph_search",
                                      "args": {"query": "supper"}}, {"id": "f2", "name": "look"}]}},
     [ToolAsked("f1", "graph_search", {"query": "supper"}), ToolAsked("f2", "look", {})]),
    ({"toolCallCancellation": {"ids": ["f1"]}}, [ToolsDropped(("f1",))]),
    ({"usageMetadata": {
        "promptTokensDetails": [{"modality": "AUDIO", "tokenCount": 5},
                                {"modality": "TEXT", "tokenCount": 7}],
        "candidatesTokensDetails": [{"modality": "AUDIO", "tokenCount": 3}],
        "thoughtsTokenCount": 2}},
     [Used({"in_audio": 5, "in_text": 7, "out_audio": 3, "out_text": 2})]),
    ({"somethingNew": {}}, []), ({"serverContent": {"generationComplete": True}}, []),
])
def test_a_message_says_these_things_in_this_order(message, events) -> None:
    assert read(message) == events


_OVER = {"serverContent": {"turnComplete": True}}


class Token:
    project_id = "generated-project"

    async def access_token(self, **_: Any) -> str:
        return "generated-token"


@asynccontextmanager
async def _service(
    monkeypatch, *, refuses: bool = False, says: tuple[Any, ...] = (_OVER,),
) -> AsyncIterator[tuple[GeminiLive, list]]:
    """It `says` the same after each message it is sent."""
    came: list[Any] = []

    async def live(request: web.Request) -> web.StreamResponse:
        came.append(request.headers["Authorization"])
        line = web.WebSocketResponse()
        await line.prepare(request)
        came.append(json.loads(await line.receive_str()))
        if refuses:
            await line.close(code=1007, message=b"planted words of the instructions")
            return line
        await line.send_bytes(b'{"setupComplete": {}}')
        async for message in line:
            came.append(json.loads(message.data))
            for each in says:
                await line.send_json(each)
        return line

    app = web.Application()
    app.router.add_get("/live", live)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = runner.addresses[0][1]
    monkeypatch.setattr("nora.calls.adapters.gemini.vertex_live_address",
                        lambda *_: (f"http://127.0.0.1:{port}/live", "models/generated"))
    async with aiohttp.ClientSession() as session:
        yield GeminiLive(session=session, credentials=Token(), project="generated-project",
                         location="asia-south1", model="generated", voice="Aoede",
                         language="yue-HK"), came
    await runner.cleanup()


async def test_a_line_is_set_up_and_carries_sound_words_and_answers(monkeypatch) -> None:
    tool = Tool("graph_search", "Look.", {"type": "object"})
    async with (_service(monkeypatch) as (gemini, came), asyncio.timeout(10),
                gemini.connect("Be brief.", [tool]) as line):
        events = line.events()
        for sent in (line.hear(b"\1\2"), line.see(b"jpeg"), line.tell("(camera)", answer=False)):
            await sent
            assert await anext(events) == TurnOver()
    authorization, setup, heard, seen, told = came
    assert authorization == "Bearer generated-token"
    setup = setup["setup"]
    assert setup["model"] == "models/generated"
    assert setup["systemInstruction"]["parts"] == [{"text": "Be brief."}]
    assert [one["name"] for one in setup["tools"][0]["functionDeclarations"]] == ["graph_search"]
    assert setup["generationConfig"]["speechConfig"]["languageCode"] == "yue-HK"
    assert heard == {"realtimeInput": {"audio": {
        "mimeType": "audio/pcm;rate=16000", "data": SOUND}}}
    assert seen["realtimeInput"]["video"]["mimeType"] == "image/jpeg"
    assert told["clientContent"]["turnComplete"] is False


def _asks(*names: str) -> dict[str, Any]:
    return {"toolCall": {"functionCalls": [{"id": name, "name": "look"} for name in names]}}


@pytest.mark.parametrize("says", [
    (_asks("f1", "f2", "f3"), _OVER), (_asks("f1"), _asks("f2", "f3"), _OVER)])
async def test_what_she_asked_for_in_one_turn_is_answered_in_one_message(monkeypatch, says) -> None:
    """The real service goes on once for each message of answers, and so said the same twice."""
    says = (*says, {"toolCallCancellation": {"ids": ["f3"]}})
    async with (_service(monkeypatch, says=says) as (gemini, came), asyncio.timeout(10),
                gemini.connect("Be brief.", []) as line):
        events = line.events()
        await line.hear(b"\1\2")
        first, second, _third, over, dropped = [await anext(events) for _ in range(5)]
        assert (over, dropped) == (TurnOver(), ToolsDropped(("f3",)))
        await line.give(second, "two")
        assert not [m for m in came[2:] if "toolResponse" in m]
        await line.give(first, "one")
        await anext(events)
    [answers] = [m["toolResponse"]["functionResponses"] for m in came[2:] if "toolResponse" in m]
    assert answers == [{"id": "f1", "name": "look", "response": {"result": "one"}},
                       {"id": "f2", "name": "look", "response": {"result": "two"}}]


async def test_a_refused_setup_is_unavailable_and_its_reason_is_not_logged(
    monkeypatch, caplog,
) -> None:
    async with _service(monkeypatch, refuses=True) as (gemini, _came):
        with pytest.raises(SpeechUnavailableError):
            async with gemini.connect("Be brief.", []):
                pass
    assert "1007" in caplog.text and "planted" not in caplog.text
