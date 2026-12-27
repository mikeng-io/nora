"""Gemini Live on Vertex AI as a `SpeechModel`. The installation's Google sign-in stays here; no
sound, picture or word of a call is logged."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from collections.abc import AsyncIterator, Collection, Mapping, Sequence
from contextlib import asynccontextmanager
from typing import Any

import aiohttp

from nora.calls.domain.speech import (
    Interrupted,
    NoraSaid,
    NoraSound,
    PersonSaid,
    PersonSpeaking,
    SpeechEvent,
    SpeechLine,
    SpeechUnavailableError,
    Tool,
    ToolAsked,
    ToolsDropped,
    TurnOver,
    Used,
)
from nora.infra.google.cloud_auth import (
    GoogleCloudAuthError,
    VertexTokenProvider,
    vertex_live_address,
)

log = logging.getLogger("nora.calls.gemini")

_CONNECT_SECONDS = 15.0
#: How long a silence ends what the person was saying.
_SILENCE_MS = 600
#: All that is still in memory is charged again at each answer, so past the first number of tokens
#: the oldest talk is let go until the second is left. The instructions always stay.
_FORGET_AT, _KEEP = 60_000, 40_000
#: How the parts of what an answer cost are named, by direction.
_COSTS = (("promptTokensDetails", "in"), ("candidatesTokensDetails", "out"))


class GeminiLive:
    def __init__(
        self, *, session: aiohttp.ClientSession, credentials: VertexTokenProvider, project: str,
        location: str, model: str, voice: str, language: str,
    ) -> None:
        self._address, self._model = vertex_live_address(project, location, model)
        self._session, self._credentials = session, credentials
        self._voice, self._language = voice, language

    @asynccontextmanager
    async def connect(
        self, instructions: str, tools: Sequence[Tool],
    ) -> AsyncIterator[SpeechLine]:
        try:
            async with asyncio.timeout(_CONNECT_SECONDS):
                token = await self._credentials.access_token()
                socket = await self._session.ws_connect(
                    self._address, headers={"Authorization": f"Bearer {token}"},
                    max_msg_size=0, heartbeat=20.0)
        except (GoogleCloudAuthError, aiohttp.ClientError, TimeoutError, OSError) as exc:
            raise SpeechUnavailableError(type(exc).__name__) from None
        try:
            line = _Line(socket)
            async with asyncio.timeout(_CONNECT_SECONDS):
                await line.send({"setup": self._setup(instructions, tools)})
                await line.ready()
            yield line
        except TimeoutError as exc:
            raise SpeechUnavailableError(type(exc).__name__) from None
        finally:
            await socket.close()

    def _setup(self, instructions: str, tools: Sequence[Tool]) -> dict[str, Any]:
        return {
            "model": self._model,
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {
                    "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": self._voice}},
                    "languageCode": self._language}},
            "systemInstruction": {"parts": [{"text": instructions}]},
            "tools": [{"functionDeclarations": [
                {"name": tool.name, "description": tool.description,
                 "parametersJsonSchema": dict(tool.parameters)} for tool in tools]}],
            "realtimeInputConfig": {
                "automaticActivityDetection": {"silenceDurationMs": _SILENCE_MS}},
            "inputAudioTranscription": {}, "outputAudioTranscription": {},
            "contextWindowCompression": {
                "triggerTokens": _FORGET_AT, "slidingWindow": {"targetTokens": _KEEP}},
        }


class _Line:
    def __init__(self, socket: aiohttp.ClientWebSocketResponse) -> None:
        self._socket = socket
        #: What she asked for in each turn, and the answers there are to it by now.
        self._asked: list[dict[str, dict[str, Any] | None]] = []
        self._same_turn = False

    async def send(self, message: Mapping[str, Any]) -> None:
        try:
            await self._socket.send_json(message)
        except (ConnectionError, aiohttp.ClientError, RuntimeError) as exc:
            raise SpeechUnavailableError(type(exc).__name__) from None

    async def ready(self) -> None:
        async for told in self._told():
            if "setupComplete" in told:
                return
        # Its reason can repeat what it was sent, so only the number is told.
        log.error("the speech model refused the call: %s", self._socket.close_code)
        raise SpeechUnavailableError("refused")

    async def _told(self) -> AsyncIterator[dict[str, Any]]:
        async for message in self._socket:
            if message.type not in (aiohttp.WSMsgType.TEXT, aiohttp.WSMsgType.BINARY):
                return
            yield json.loads(message.data)

    async def events(self) -> AsyncIterator[SpeechEvent]:
        async for told in self._told():
            events = read(told)
            for event in events:
                if isinstance(event, ToolAsked):
                    if not (self._same_turn and self._asked):
                        self._asked.append({})
                    self._asked[-1][event.id], self._same_turn = None, True
            for event in events:
                if isinstance(event, ToolsDropped):
                    await self._dropped(event.ids)
                elif isinstance(event, TurnOver):
                    self._same_turn = False
                yield event
        log.info("the speech model closed the line: %s", self._socket.close_code)

    async def hear(self, sound: bytes) -> None:
        await self._live("audio", "audio/pcm;rate=16000", sound)

    async def see(self, jpeg: bytes) -> None:
        await self._live("video", "image/jpeg", jpeg)

    async def _live(self, kind: str, mime: str, data: bytes) -> None:
        await self.send({"realtimeInput": {kind: {
            "mimeType": mime, "data": base64.b64encode(data).decode()}}})

    async def tell(self, text: str, *, answer: bool) -> None:
        await self.send({"clientContent": {
            "turns": [{"role": "user", "parts": [{"text": text}]}], "turnComplete": answer}})

    async def give(self, asked: ToolAsked, answer: str) -> None:
        """The model goes on once for each message of answers, so what it asked for together is
        answered together: else it says the same twice."""
        for together in self._asked:
            if asked.id in together:
                together[asked.id] = {
                    "id": asked.id, "name": asked.name, "response": {"result": answer}}
        await self._answer()

    async def _dropped(self, ids: Collection[str]) -> None:
        for together in self._asked:
            for each in ids:
                together.pop(each, None)
        await self._answer()

    async def _answer(self) -> None:
        ready = [one for one in self._asked if None not in one.values()]
        self._asked = [one for one in self._asked if None in one.values()]
        for together in filter(None, ready):
            await self.send({"toolResponse": {"functionResponses": list(together.values())}})


def read(told: Mapping[str, Any]) -> list[SpeechEvent]:
    """What one message of the model says, in the order it is to be taken: that she was
    interrupted before what is new, and her sound before the words of it."""
    events: list[SpeechEvent] = []
    content = told.get("serverContent") or {}
    if kind := (told.get("voiceActivity") or {}).get("type"):
        events.append(PersonSpeaking(on=kind == "ACTIVITY_START"))
    if content.get("interrupted"):
        events.append(Interrupted())
    if words := (content.get("inputTranscription") or {}).get("text"):
        events.append(PersonSaid(words))
    for part in (content.get("modelTurn") or {}).get("parts", ()):
        if data := (part.get("inlineData") or {}).get("data"):
            events.append(NoraSound(base64.b64decode(data)))
    if words := (content.get("outputTranscription") or {}).get("text"):
        events.append(NoraSaid(words))
    for call in (told.get("toolCall") or {}).get("functionCalls", ()):
        events.append(ToolAsked(str(call.get("id")), str(call.get("name")), call.get("args") or {}))
    if ids := (told.get("toolCallCancellation") or {}).get("ids"):
        events.append(ToolsDropped(tuple(map(str, ids))))
    if content.get("turnComplete"):
        events.append(TurnOver())
    if used := told.get("usageMetadata"):
        units: dict[str, int] = {}
        for field, way in _COSTS:
            for entry in used.get(field) or ():
                name = f"{way}_{str(entry.get('modality', 'text')).lower()}"
                units[name] = units.get(name, 0) + int(entry.get("tokenCount") or 0)
        if thought := used.get("thoughtsTokenCount"):
            units["out_text"] = units.get("out_text", 0) + int(thought)
        events.append(Used(units))
    return events
