"""The transcript of a completed utterance, from the local `stt` service's OpenAI-compatible
endpoint: the sound never leaves the box. A failure is tried once more with `language` unset, in
case the pinned one is what the engine choked on, and then the utterance is dropped.
"""

from __future__ import annotations

import asyncio
import logging

import aiohttp

log = logging.getLogger("wakegate.stt")


def _multipart(model: str, language: str | None, wav: bytes) -> tuple[str, bytes]:
    boundary = "----wakegate-stt"
    parts = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="model"\r\n\r\n'
        f"{model}\r\n"
    )
    if language is not None:
        parts += (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="language"\r\n\r\n'
            f"{language}\r\n"
        )
    parts += (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="utterance.wav"\r\n'
        f"Content-Type: audio/wav\r\n\r\n"
    )
    return boundary, parts.encode() + wav + f"\r\n--{boundary}--\r\n".encode()


async def transcribe(
    session: aiohttp.ClientSession,
    *,
    stt_url: str,
    model: str,
    language: str | None,
    wav: bytes,
) -> str | None:
    """One utterance -> transcript text, or None (dropped). Never raises:
    a dead STT service must not take the wake loop down with it."""
    url = stt_url.rstrip("/") + "/v1/audio/transcriptions"
    for attempt_language in (language, None) if language is not None else (None,):
        boundary, body = _multipart(model, attempt_language, wav)
        try:
            async with session.post(
                url,
                headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
                data=body,
            ) as response:
                if response.status != 200:
                    log.warning("stt refused (http %s, language=%r)", response.status, attempt_language)
                    continue
                payload = await response.json(content_type=None)
                text = (payload or {}).get("text") or ""
                text = str(text).strip()
                if not text:
                    log.info("stt returned an empty transcript (language=%r)", attempt_language)
                    continue
                return text
        except asyncio.CancelledError:
            raise  # shutdown is not a transcription failure
        except (TimeoutError, aiohttp.ClientError) as exc:
            log.warning("stt unreachable (%s, language=%r)", type(exc).__name__, attempt_language)
        except Exception:
            log.exception("transcribe failed (language=%r)", attempt_language)
    return None
