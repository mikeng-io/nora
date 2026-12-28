"""Transcribe voice notes locally so audio stays private. Use engine-specific language codes
because unsupported regional tags silently select autodetection. Failed reads retain the bare
handle.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import aiohttp

from nora.domain.ports import SttResult
from nora.domain.usage import measured

log = logging.getLogger("nora.speech")

__all__ = ["SenseVoiceTranscriber"]


class SenseVoiceTranscriber:
    """Share the local transcription endpoint and default to the noise-detection model already
    loaded by the service.
    """

    def __init__(
        self, *, endpoint: str, language: str = "yue", timeout_seconds: float = 30.0,
        model: str = "noise-detection",
    ) -> None:
        self._url = endpoint.rstrip("/") + "/v1/audio/transcriptions"
        self._language = language
        self._model = model
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)

    async def transcribe(
        self, *, data: bytes, media_type: str, language: str = "",
    ) -> SttResult:
        """Reject known non-audio types. Allow an empty type because the caller already checked
        the voice-note flag and a missing header must not lose a recording.
        """
        if media_type and not media_type.startswith("audio/"):
            return SttResult(available=False, reason="unsupported")
        lang = language or self._language
        boundary = "----nora-stt"
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="model"\r\n\r\n'
            f"{self._model}\r\n"
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="language"\r\n\r\n'
            f"{lang}\r\n"
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="voice-note"\r\n'
            f"Content-Type: {media_type}\r\n\r\n"
        ).encode() + data + f"\r\n--{boundary}--\r\n".encode()
        try:
            with measured("listening", self._model) as call:
                async with (
                    aiohttp.ClientSession(timeout=self._timeout) as session,
                    session.post(
                        self._url,
                        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
                        data=body,
                    ) as response,
                ):
                    if response.status != 200:
                        call.refused(response.status)
                        log.warning("stt refused (http %s)", response.status)
                        return SttResult(available=False, reason="error")
                    payload: Any = await response.json(content_type=None)
                    text = (payload or {}).get("text") or ""
        except asyncio.CancelledError:
            raise                       # shutdown is not a transcription failure
        except (TimeoutError, aiohttp.ClientError) as exc:
            log.warning("stt unreachable (%s)", type(exc).__name__)
            reason = "timeout" if isinstance(exc, TimeoutError) else "error"
            return SttResult(available=False, reason=reason)
        except Exception:
            log.exception("transcribe failed")
            return SttResult(available=False, reason="error")

        if not text:
            # A legitimate 200 with no words (silent/wordless voice note) is
            # NOT the same failure as an unreachable/erroring endpoint — kept
            # a distinct reason so the metric can tell them apart.
            log.info("stt returned an empty transcript")
            return SttResult(available=False, reason="empty")
        return SttResult(available=True, text=text)
