"""Outbound Cantonese speech via Google Cloud Vertex AI Gemini-TTS.

Sends pure reply text only (never `systemInstruction` or spoken style prompts),
validates returned WAV/PCM audio under byte limits, and returns WAV bytes or
an unavailable `SpeakResult` without raising.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import re
import wave
from typing import Any, Protocol

import httpx

from nora.domain.ports import SpeakResult
from nora.domain.usage import measured
from nora.infra.google.cloud_auth import (
    CLOUD_PLATFORM_SCOPE,
    GoogleCloudAuthError,
    VertexTokenProvider,
    read_bounded_response,
    vertex_generate_content_url,
)

log = logging.getLogger("nora.speech")

__all__ = ["DEFAULT_LANGUAGE_CODE", "DEFAULT_MODEL", "DEFAULT_VOICE", "VertexTtsSpeaker"]

DEFAULT_MODEL = "gemini-3.8-flash-tts"
DEFAULT_VOICE = "Aoede"
DEFAULT_LANGUAGE_CODE = "yue-HK"
_WAV_MEDIA_TYPE = "audio/wav"
_RATE_RE = re.compile(r"(?:^|[;\s])rate=(\d+)", re.IGNORECASE)
_MIN_SAMPLE_RATE = 8000
_MAX_SAMPLE_RATE = 192000
_MAX_TTS_RESPONSE_BYTES = 12 * 1024 * 1024
_MAX_TTS_AUDIO_BYTES = 8 * 1024 * 1024
_WAV_MIMES = frozenset({"audio/wav", "audio/x-wav"})
_PCM_MIMES = frozenset({"audio/l16", "audio/pcm"})


class TextFormatter(Protocol):
    """Normalises reply text before synthesis; never raises."""

    async def format(self, *, text: str) -> str: ...


def _pcm16_to_wav(pcm: bytes, *, sample_rate: int = 24000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buf.getvalue()


def _parse_sample_rate(mime_type: str, default: int = 24000) -> int | None:
    match = _RATE_RE.search(mime_type)
    rate = int(match.group(1)) if match else default
    if not (_MIN_SAMPLE_RATE <= rate <= _MAX_SAMPLE_RATE):
        return None
    return rate


def _is_valid_wav(raw: bytes) -> bool:
    if len(raw) < 44 or not (raw.startswith(b"RIFF") and raw[8:12] == b"WAVE"):
        return False
    try:
        with wave.open(io.BytesIO(raw), "rb") as wf:
            channels = wf.getnchannels()
            width = wf.getsampwidth()
            rate = wf.getframerate()
            frames = wf.getnframes()
            if channels not in (1, 2) or width not in (1, 2, 3, 4):
                return False
            if not (_MIN_SAMPLE_RATE <= rate <= _MAX_SAMPLE_RATE) or frames <= 0:
                return False
            data = wf.readframes(frames)
            return len(data) == frames * channels * width
    except (wave.Error, EOFError, OSError, ValueError):
        return False


class VertexTtsSpeaker:
    """Satisfies `nora.domain.ports.Speaker` via Vertex AI Gemini-TTS."""

    def __init__(
        self,
        *,
        credentials: VertexTokenProvider,
        voice: str = DEFAULT_VOICE,
        model: str = DEFAULT_MODEL,
        location: str = "global",
        language_code: str = DEFAULT_LANGUAGE_CODE,
        timeout_seconds: float = 30.0,
        base_url: str = "",
        transport: httpx.AsyncBaseTransport | None = None,
        formatter: TextFormatter | None = None,
    ) -> None:
        self._credentials = credentials
        self._voice = voice.strip() or DEFAULT_VOICE
        self._model = model.strip() or DEFAULT_MODEL
        self._location = location.strip() or "global"
        self._language_code = language_code.strip() or DEFAULT_LANGUAGE_CODE
        self._timeout = httpx.Timeout(timeout_seconds)
        self._base_url = base_url
        self._transport = transport
        self._formatter = formatter

    async def speak(self, *, text: str, voice: str = "") -> SpeakResult:
        """Synthesize `text` into audio bytes, or an unavailable result — never raises."""
        if not text.strip():
            return SpeakResult(available=False, reason="empty")
        if self._formatter is not None:
            text = await self._formatted(self._formatter, text)
            if not text.strip():
                return SpeakResult(available=False, reason="empty")

        chosen_voice = voice.strip() or self._voice
        payload: dict[str, Any] = {
            "contents": [{"role": "user", "parts": [{"text": text}]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {
                    "voiceConfig": {
                        "prebuiltVoiceConfig": {"voiceName": chosen_voice},
                    },
                    "languageCode": self._language_code,
                },
            },
        }
        try:
            url = vertex_generate_content_url(
                self._credentials.project_id,
                self._location,
                self._model,
                base_url=self._base_url,
            )
        except ValueError:
            log.warning("vertex tts endpoint config invalid")
            return SpeakResult(available=False, reason="error")

        try:
            token = await self._credentials.access_token(scope=CLOUD_PLATFORM_SCOPE)
        except GoogleCloudAuthError as exc:
            log.warning("vertex tts auth failed: %s", exc.reason)
            return SpeakResult(available=False, reason="error")
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("vertex tts token provider raised")
            return SpeakResult(available=False, reason="error")

        try:
            with measured("speaking", self._model) as call:
                async with (
                    httpx.AsyncClient(
                        timeout=self._timeout,
                        transport=self._transport,
                    ) as client,
                    client.stream(
                        "POST",
                        url,
                        headers={
                            "Authorization": f"Bearer {token}",
                            "Content-Type": "application/json",
                        },
                        json=payload,
                    ) as resp,
                ):
                    status = resp.status_code
                    body = await read_bounded_response(resp, _MAX_TTS_RESPONSE_BYTES)
                if status != 200 or body is None:
                    call.refused(status)
                else:
                    call.read(body, input="promptTokenCount",
                              output=("candidatesTokenCount", "thoughtsTokenCount"))
        except asyncio.CancelledError:
            raise
        except httpx.TimeoutException:
            log.warning("vertex tts timed out")
            return SpeakResult(available=False, reason="timeout")
        except httpx.HTTPError as exc:
            log.warning("vertex tts unreachable (%s)", type(exc).__name__)
            return SpeakResult(available=False, reason="error")
        except Exception:
            log.exception("vertex tts request failed")
            return SpeakResult(available=False, reason="error")

        if body is None:
            log.warning("vertex tts response exceeded size cap (%d bytes)", _MAX_TTS_RESPONSE_BYTES)
            return SpeakResult(available=False, reason="error")
        if status != 200:
            log.warning("vertex tts refused (http %d)", status)
            return SpeakResult(available=False, reason="error")

        return self._decode_audio(body)

    def _decode_audio(self, body: bytes) -> SpeakResult:
        try:
            data: Any = json.loads(body)
        except ValueError:
            log.warning("vertex tts returned non-JSON body")
            return SpeakResult(available=False, reason="error")
        if not isinstance(data, dict):
            return SpeakResult(available=False, reason="error")

        candidates = data.get("candidates")
        if not isinstance(candidates, list):
            return SpeakResult(available=False, reason="empty")

        for cand in candidates:
            if not isinstance(cand, dict):
                continue
            content = cand.get("content")
            if not isinstance(content, dict):
                continue
            parts = content.get("parts")
            if not isinstance(parts, list):
                continue
            for part in parts:
                if not isinstance(part, dict):
                    continue
                inline = part.get("inlineData") or part.get("inline_data")
                if not isinstance(inline, dict):
                    continue
                mime = str(inline.get("mimeType") or "")
                b64 = inline.get("data")
                if not mime.lower().startswith("audio/") or not isinstance(b64, str) or not b64:
                    continue
                return self._decode_inline_audio(mime, b64)

        return SpeakResult(available=False, reason="empty")

    def _decode_inline_audio(self, mime: str, b64: str) -> SpeakResult:
        if len(b64) > (_MAX_TTS_AUDIO_BYTES * 4 // 3) + 8:
            log.warning("vertex tts audio exceeded size cap")
            return SpeakResult(available=False, reason="error")
        try:
            raw = base64.b64decode(b64, validate=True)
        except ValueError:
            log.warning("vertex tts returned invalid base64 audio")
            return SpeakResult(available=False, reason="error")
        if not raw:
            return SpeakResult(available=False, reason="empty")
        if len(raw) > _MAX_TTS_AUDIO_BYTES:
            return SpeakResult(available=False, reason="error")

        base_mime = mime.split(";", 1)[0].strip().lower()
        if base_mime in _PCM_MIMES:
            rate = _parse_sample_rate(mime)
            if rate is None or len(raw) % 2 != 0:
                log.warning("vertex tts returned invalid PCM audio")
                return SpeakResult(available=False, reason="error")
            try:
                wav = _pcm16_to_wav(raw, sample_rate=rate)
            except (wave.Error, OSError, ValueError):
                log.warning("vertex tts failed to wrap PCM as WAV")
                return SpeakResult(available=False, reason="error")
            if len(wav) > _MAX_TTS_AUDIO_BYTES:
                log.warning("vertex tts wrapped WAV exceeded size cap")
                return SpeakResult(available=False, reason="error")
            return SpeakResult(available=True, audio=wav, media_type=_WAV_MEDIA_TYPE)
        if base_mime in _WAV_MIMES:
            if not _is_valid_wav(raw):
                log.warning("vertex tts returned malformed WAV container")
                return SpeakResult(available=False, reason="error")
            return SpeakResult(available=True, audio=raw, media_type=_WAV_MEDIA_TYPE)

        log.warning("vertex tts returned unsupported audio media type")
        return SpeakResult(available=False, reason="error")

    @staticmethod
    async def _formatted(formatter: TextFormatter, text: str) -> str:
        try:
            return await formatter.format(text=text)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("vertex tts formatter raised; speaking raw reply")
            return text
