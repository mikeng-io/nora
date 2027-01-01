"""Qwen3.8-Omni-Flash-Realtime on QwenCloud as a `SpeechModel`. The API key stays here; no sound,
picture, prompt or word of a call is logged."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import quote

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
    TurnOver,
    Used,
)

log = logging.getLogger("nora.calls.qwen")

_CONNECT_SECONDS = 15.0
#: How long a silence ends what the person was saying.
_SILENCE_MS = 600
#: QwenCloud rejects base64 images past 256 KiB (~192 KiB raw).
_MAX_IMAGE_BYTES = 190_000
_ASR_MODEL = "qwen3-asr-flash-realtime"
_COSTS = (("input_tokens_details", "in"), ("output_tokens_details", "out"))
_MODALITIES = ("audio", "text", "image", "video")


def qwen_realtime_address(location: str, model: str) -> str:
    """WebSocket endpoint on QwenCloud for a regional Qwen-Omni-Realtime model."""
    return (
        f"wss://{location}.maas.qwencloudapi.com/api-ws/v1/realtime?model={quote(model, safe='')}"
    )


class QwenOmniRealtime:
    def __init__(
        self, *, session: aiohttp.ClientSession, api_key: str,
        location: str, model: str, voice: str,
    ) -> None:
        self._address = qwen_realtime_address(location, model)
        self._session, self._api_key = session, api_key
        self._voice = voice

    @asynccontextmanager
    async def connect(
        self, instructions: str, tools: Sequence[Tool],
    ) -> AsyncIterator[SpeechLine]:
        try:
            async with asyncio.timeout(_CONNECT_SECONDS):
                socket = await self._session.ws_connect(
                    self._address, headers={"Authorization": f"Bearer {self._api_key}"},
                    max_msg_size=0, heartbeat=20.0)
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            raise SpeechUnavailableError(type(exc).__name__) from None
        try:
            line = _Line(socket)
            async with asyncio.timeout(_CONNECT_SECONDS):
                await line.send(self._setup(instructions, tools))
                await line.ready()
            yield line
        except TimeoutError as exc:
            raise SpeechUnavailableError(type(exc).__name__) from None
        finally:
            await socket.close()

    def _setup(self, instructions: str, tools: Sequence[Tool]) -> dict[str, Any]:
        session: dict[str, Any] = {
            "modalities": ["text", "audio"],
            "instructions": instructions,
            "voice": self._voice,
            "turn_detection": {"type": "server_vad", "silence_duration_ms": _SILENCE_MS},
            "audio": {
                "input": {"format": {"type": "pcm", "sample_rate": 16000}},
                "output": {"voice": self._voice, "format": {"type": "pcm", "sample_rate": 24000}},
            },
            "input_audio_transcription": {"model": _ASR_MODEL},
        }
        if tools:
            session["tools"] = [
                {
                    "type": "function",
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": dict(tool.parameters),
                }
                for tool in tools
            ]
            session["tool_choice"] = "auto"
        return {"event_id": uuid.uuid4().hex, "type": "session.update", "session": session}


class _Line:
    def __init__(self, socket: aiohttp.ClientWebSocketResponse) -> None:
        self._socket = socket
        #: Tool calls from the response still open; closed into `_closed_turns` at `response.done`.
        self._open_turn: dict[str, str | None] | None = None
        self._closed_turns: list[dict[str, str | None]] = []
        #: Qwen allows only one active response at a time; queue `response.create` while active.
        self._response_active = False
        self._pending_create = False
        #: Qwen requires at least one audio frame before any image frame arrives.
        self._heard = False

    async def send(self, message: Mapping[str, Any]) -> None:
        try:
            await self._socket.send_json(message)
        except (ConnectionError, aiohttp.ClientError, RuntimeError) as exc:
            raise SpeechUnavailableError(type(exc).__name__) from None

    async def ready(self) -> None:
        async for told in self._told():
            kind = told.get("type")
            if kind == "session.updated":
                return
            if kind == "error":
                # Error text can echo instructions, so only the code is logged.
                code = (told.get("error") or {}).get("code")
                log.error("the speech model refused the call: %s", code)
                raise SpeechUnavailableError("refused")
        log.error("the speech model refused the call: %s", self._socket.close_code)
        raise SpeechUnavailableError("refused")

    async def _told(self) -> AsyncIterator[dict[str, Any]]:
        async for message in self._socket:
            if message.type not in (aiohttp.WSMsgType.TEXT, aiohttp.WSMsgType.BINARY):
                return
            yield json.loads(message.data)

    async def events(self) -> AsyncIterator[SpeechEvent]:
        async for told in self._told():
            kind = told.get("type")
            if kind == "error":
                code = (told.get("error") or {}).get("code")
                log.warning("the speech model answered with an error: %s", code)
                if code != "conversation_already_has_active_response":
                    self._response_active = False
                continue
            if kind == "conversation.item.input_audio_transcription.failed":
                code = (told.get("error") or {}).get("code")
                log.warning("speech transcription failed: %s", code)
                continue
            if kind == "response.created":
                self._response_active = True
                continue
            if kind == "response.done":
                response = told.get("response") or {}
                if response.get("status") == "failed":
                    err = (response.get("status_details") or {}).get("error") or {}
                    log.warning("the speech model response failed: %s", err.get("code"))
                self._response_active = False
                if self._open_turn is not None:
                    self._closed_turns.append(self._open_turn)
                    self._open_turn = None
                await self._flush()
            events = read(told)
            for event in events:
                if isinstance(event, ToolAsked):
                    if self._open_turn is None:
                        self._open_turn = {}
                    self._open_turn[event.id] = None
            for event in events:
                yield event
        log.info("the speech model closed the line: %s", self._socket.close_code)

    async def hear(self, sound: bytes) -> None:
        self._heard = True
        await self.send({
            "event_id": uuid.uuid4().hex,
            "type": "input_audio_buffer.append",
            "audio": base64.b64encode(sound).decode(),
        })

    async def see(self, jpeg: bytes) -> None:
        if not self._heard or not jpeg:
            return
        if len(jpeg) > _MAX_IMAGE_BYTES:
            log.warning("dropped oversized camera picture: %d bytes", len(jpeg))
            return
        await self.send({
            "event_id": uuid.uuid4().hex,
            "type": "input_image_buffer.append",
            "image": base64.b64encode(jpeg).decode(),
        })

    async def tell(self, text: str, *, answer: bool) -> None:
        await self.send({
            "event_id": uuid.uuid4().hex,
            "type": "conversation.item.create",
            "item": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": text}],
            },
        })
        if answer:
            self._pending_create = True
            await self._flush()

    async def give(self, asked: ToolAsked, answer: str) -> None:
        """All tool calls from one turn are held until `response.done`, then answered together
        before one `response.create`."""
        if self._open_turn is not None and asked.id in self._open_turn:
            self._open_turn[asked.id] = answer
            return
        for together in self._closed_turns:
            if asked.id in together:
                together[asked.id] = answer
        await self._flush()

    async def _flush(self) -> None:
        if self._response_active:
            return
        for idx, together in enumerate(self._closed_turns):
            if together and None not in together.values():
                self._closed_turns.pop(idx)
                for call_id, output in together.items():
                    await self.send({
                        "event_id": uuid.uuid4().hex,
                        "type": "conversation.item.create",
                        "item": {
                            "type": "function_call_output",
                            "call_id": call_id,
                            "output": output or "",
                        },
                    })
                self._response_active = True
                self._pending_create = False
                await self.send({"event_id": uuid.uuid4().hex, "type": "response.create"})
                return
        if self._pending_create:
            self._pending_create = False
            self._response_active = True
            await self.send({"event_id": uuid.uuid4().hex, "type": "response.create"})


def _parse_arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return dict(parsed) if isinstance(parsed, Mapping) else {}
    return {}


def read(told: Mapping[str, Any]) -> list[SpeechEvent]:
    """What one server event says, in the order the call host takes it."""
    kind = told.get("type")
    if kind == "input_audio_buffer.speech_started":
        return [PersonSpeaking(on=True)]
    if kind == "input_audio_buffer.speech_stopped":
        return [PersonSpeaking(on=False)]
    if kind == "conversation.item.input_audio_transcription.completed":
        words = told.get("transcript")
        return [PersonSaid(words)] if isinstance(words, str) and words else []
    if kind == "response.audio.delta":
        data = told.get("delta")
        return [NoraSound(base64.b64decode(data))] if isinstance(data, str) and data else []
    if kind == "response.audio_transcript.delta":
        words = told.get("delta")
        return [NoraSaid(words)] if isinstance(words, str) and words else []
    if kind == "response.function_call_arguments.done":
        return [ToolAsked(
            str(told.get("call_id") or ""),
            str(told.get("name") or ""),
            _parse_arguments(told.get("arguments")),
        )]
    if kind == "response.done":
        response = told.get("response") or {}
        events: list[SpeechEvent] = []
        if response.get("status") == "cancelled":
            events.append(Interrupted())
        events.append(TurnOver())
        if isinstance(usage := response.get("usage"), Mapping):
            units: dict[str, int] = {}
            for field, way in _COSTS:
                details = usage.get(field)
                if not isinstance(details, Mapping):
                    continue
                for modality in _MODALITIES:
                    count = details.get(f"{modality}_tokens")
                    if isinstance(count, int) and not isinstance(count, bool) and count > 0:
                        units[f"{way}_{modality}"] = units.get(f"{way}_{modality}", 0) + count
            if units:
                events.append(Used(units))
        return events
    return []
