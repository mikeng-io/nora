"""Send only text cleared for a shared channel to MiniMax. Use a Cantonese voice and force
Chinese,Yue because automatic selection misreads Cantonese function words. On synthesis failure
the reply still goes as text. The optional formatter rewrites only the text this request carries;
the recorded reply is never touched.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Protocol

import httpx

from nora.domain.ports import SpeakResult
from nora.domain.usage import Measured, measured

log = logging.getLogger("nora.speech")

__all__ = ["MiniMaxTtsSpeaker"]

_DEFAULT_MODEL = "speech-2.8-turbo"
# Hard-set, never "auto" — see the module docstring.
_LANGUAGE_BOOST = "Chinese,Yue"
_MEDIA_TYPE = "audio/mpeg"


class TextFormatter(Protocol):
    """Fits a reply to this voice before synthesis
    (`nora.agent.speech_format.SpeechFormatter`).
    Never raises; answers the text to speak."""

    async def format(self, *, text: str) -> str: ...


class _TransportError(Exception):
    """Try another host only when unreachable because a rejected request would fail on both and
    can incur another charge.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class MiniMaxTtsSpeaker:
    """Request MP3 explicitly so the returned media type describes the requested encoding."""

    def __init__(
        self, *, api_key: str, voice: str, model: str = _DEFAULT_MODEL,
        host: str = "https://api.minimaxi.com",
        fallback_host: str = "https://api.minimax.chat",
        timeout_seconds: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
        speed: float = 1.0,
        pitch: int = 0,
        vol: float = 1.0,
        emotion: str | None = None,
        text_normalization: bool = False,
        pronunciation: tuple[str, ...] = (),
        formatter: TextFormatter | None = None,
    ) -> None:
        self._api_key = api_key
        self._voice = voice
        self._model = model
        self._speed = speed
        self._pitch = pitch
        self._vol = vol
        self._emotion = emotion
        self._text_normalization = text_normalization
        self._pronunciation = pronunciation
        # `None` (the default, and `[speech.tts.format] mode = "off"`) sends
        # the reply exactly as written.
        self._formatter = formatter
        self._hosts = (host.rstrip("/"), fallback_host.rstrip("/"))
        self._timeout = httpx.Timeout(timeout_seconds)
        # Inject only transport so request serialization and response validation stay
        # consistent.
        self._transport = transport

    async def speak(self, *, text: str, voice: str = "") -> SpeakResult:
        """Skip empty text because silence requires no synthesis. Report failed attempts as
        unavailable.
        """
        if not text.strip():
            return SpeakResult(available=False, reason="empty")
        if self._formatter is not None:
            text = await self._formatted(self._formatter, text)
            if not text.strip():
                # Her reply was nothing but emoji or symbols: nothing to say.
                return SpeakResult(available=False, reason="empty")
        body: dict[str, Any] = {
            "model": self._model,
            "text": text,
            "stream": False,
            "voice_setting": {
                "voice_id": voice or self._voice,
                "speed": self._speed,
                "vol": self._vol,
                "pitch": self._pitch,
                **({"emotion": self._emotion} if self._emotion else {}),
                **({"text_normalization": True} if self._text_normalization else {}),
            },
            "audio_setting": {
                "sample_rate": 32000,
                "bitrate": 128000,
                "format": "mp3",
                "channel": 1,
            },
            "language_boost": _LANGUAGE_BOOST,
        }
        if self._pronunciation:
            body["pronunciation_dict"] = {"tone": list(self._pronunciation)}
        reason = "error"
        for host in self._hosts:
            try:
                return await self._measured(host, body)
            except _TransportError as exc:
                # The host itself could not be reached (DNS, refused,
                # timeout) — the documented ctrld failure mode of
                # api.minimaxi.com. The OTHER host may route fine.
                reason = exc.reason
                log.warning("tts host %s unreachable (%s)", host, reason)
            except asyncio.CancelledError:
                raise                   # shutdown is not a synthesis failure
            except Exception:
                log.exception("tts synthesis failed against %s", host)
                return SpeakResult(available=False, reason="error")
        return SpeakResult(available=False, reason=reason)

    @staticmethod
    async def _formatted(formatter: TextFormatter, text: str) -> str:
        """Fall back to original text because pacing failures must not suppress speech."""
        try:
            return await formatter.format(text=text)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("speech formatter raised; speaking the reply as written")
            return text

    async def _measured(self, host: str, body: dict[str, Any]) -> SpeakResult:
        with measured("speaking", self._model) as call:
            return await self._attempt(host, body, call)

    async def _attempt(self, host: str, body: dict[str, Any], call: Measured) -> SpeakResult:
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout, transport=self._transport,
            ) as client:
                response = await client.post(
                    host + "/v1/t2a_v2",
                    headers={
                        "Authorization": f"Bearer {self._api_key}",
                        "Content-Type": "application/json",
                    },
                    json=body,
                )
        except httpx.TimeoutException as exc:
            raise _TransportError("timeout") from exc
        except httpx.HTTPError as exc:
            raise _TransportError("error") from exc
        if response.status_code != 200:
            call.refused(response.status_code)
            log.warning("tts refused (http %s)", response.status_code)
            return SpeakResult(available=False, reason="error")
        payload: Any = response.json()
        base: Any = (payload or {}).get("base_resp") or {}
        if base.get("status_code", 0) != 0:
            call.refused(response.status_code)
            # The vendor's own refusal (auth, quota, an unknown voice) — the
            # call reached the server, so the fallback host would refuse
            # identically; do not retry it.
            log.warning(
                "tts refused by the api (status_code=%s: %s)",
                base.get("status_code"), base.get("status_msg"),
            )
            return SpeakResult(available=False, reason="error")
        hex_audio = ((payload.get("data") or {}).get("audio")) or ""
        if not hex_audio:
            # A legitimate success with no clip — kept distinct from `error`
            # so an outage and a silent synthesis never share one metric.
            log.info("tts returned empty audio")
            return SpeakResult(available=False, reason="empty")
        try:
            audio = bytes.fromhex(hex_audio)
        except ValueError:
            call.refused(response.status_code)
            log.warning("tts returned audio that is not valid hex")
            return SpeakResult(available=False, reason="error")
        if not audio:
            log.info("tts returned empty audio")
            return SpeakResult(available=False, reason="empty")
        return SpeakResult(available=True, audio=audio, media_type=_MEDIA_TYPE)
