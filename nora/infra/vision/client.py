"""Fit multimodal media calls within the turn deadline because sequential video windows and
text turns can otherwise outlast the enclosing invocation. Never raises: every failure, a blob
over the byte ceiling, a safety refusal, or a dropped audio/video payload is an unavailable
result, distinct from "described nothing".
"""

from __future__ import annotations

import asyncio
import base64
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, cast

from nora.domain.media import parse_media_type
from nora.domain.turn_deadline import seconds_left
from nora.domain.usage import UsageJob, cached_prompt_tokens

if TYPE_CHECKING:
    from openai import AsyncOpenAI

log = logging.getLogger("nora.vision")


class VisionSpanRecorder(Protocol):
    """Inject model tracing because infrastructure cannot import agent telemetry. None leaves
    calls untraced.
    """

    def start(
        self, *, messages: list[dict[str, object]],
        model_id: str, provider: str, job: UsageJob,
    ) -> object: ...
    def finish(self, span: object, *, content: str, finish_reason: str,
               input_tokens: int | None = None, output_tokens: int | None = None,
               total_tokens: int | None = None, latency_seconds: float | None = None,
               response_model: str = "", provider: str = "",
               cached_tokens: int | None = None) -> None: ...
    def fail(self, span: object, *, error: BaseException) -> None: ...

#: What a look at each kind of file is for, in the usage record.
_JOB_OF_KIND: Mapping[str, UsageJob] = {"video": "watching", "audio": "listening"}

# Reserve time for text and divide by sequential waves only because concurrent tool calls
# overlap.
VISION_LOOP_SHARE = 0.6

# Shared with the bounded batches in read_video_windows.
VISION_WINDOW_CONCURRENCY = 3

#: Whole-read budget: two per-call ceilings permit a timed-out window recovery.
#: Per-call, turn and look deadlines can only shorten the time available.
VIDEO_READ_SECONDS = 240.0

# Authored, fixed, and small — never model-supplied. The description it asks for
# is untrusted egress, screened by the tool on every serve.
_PROMPT = "Describe this image. If it contains text in it, transcribe that text."

# Keep prompts independent of caller text because a sender could otherwise steer descriptions
# returned to the room.
DESCRIBE_PROMPTS = {
    "image": _PROMPT,
    # Ask to omit phone, ID and account numbers because screening misses spoken and spaced
    # forms. This cannot guarantee redaction. Addresses are allowed because the rooms are
    # trusted.
    "audio": (
        "Say what this audio is about — the tone, and who is speaking if that "
        "is clear — and transcribe what is said, in the language it is spoken "
        "in. Leave out any phone number, ID number or account number you hear. "
        "If nothing is audible, say so."
    ),
    # Include speech alongside action and screen text because the video path retains audio.
    "video": (
        "Describe what happens in this video, and transcribe any text on screen. "
        "If people speak, transcribe what they say, in the language they speak "
        "it, and leave out any phone number, ID number or account number."
    ),
}


# Map MIME subtypes explicitly because audio format tokens differ. Refuse unknown formats rather
# than guessing.
_AUDIO_FORMATS = {
    "wav": "wav", "x-wav": "wav", "wave": "wav", "vnd.wave": "wav",
    "mpeg": "mp3", "mp3": "mp3", "mpeg3": "mp3", "x-mpeg-3": "mp3",
    "mp4": "m4a", "x-m4a": "m4a", "aac": "aac", "aacp": "aac",
    "ogg": "ogg", "opus": "opus", "webm": "webm", "flac": "flac", "x-flac": "flac",
}

#: Finish reasons that signal a provider safety, copyright or policy block rather than completion.
_REFUSAL_FINISH_REASONS = frozenset({
    "content_filter", "safety", "recitation", "prohibited_content", "blocklist", "spii",
})

#: Minimum extra prompt tokens above a strict lower bound on text tokens that prove
#: audio or video bytes arrived. Chosen below 1 s of audio (~32 tok/s) and 1 video frame (~70 tok)
#: so short valid media is accepted when text and short media cannot be separated.
_MIN_MEDIA_PROMPT_TOKENS = {
    "audio": 25,
    "video": 45,
}


class MediaRefusalError(Exception):
    """The provider blocked or refused the media read; never retry and never invent a summary."""


class MediaPayloadDroppedError(Exception):
    """Reported prompt tokens match text-only input, showing the gateway dropped audio or video."""


def _checked(response: object, *, what: str) -> str:
    """Raise on refusal, error body or truncation because blocked output is unavailable."""
    if getattr(response, "error", None):
        raise RuntimeError(f"{what} returned an error payload")
    choices = getattr(response, "choices", None)
    if choices is None:
        raise RuntimeError(f"{what} returned no choices field")
    if len(choices) == 0:
        raise MediaRefusalError(f"{what} returned empty choices")
    choice = choices[0]
    finish_reason = str(getattr(choice, "finish_reason", "") or "").strip().lower()
    if finish_reason == "length":
        raise ValueError(
            f"{what} was cut off at max_tokens — a truncated description "
            f"reads exactly like a complete one, so it is unavailable, not short"
        )
    if (
        finish_reason in _REFUSAL_FINISH_REASONS
        or finish_reason.startswith("content_filter")
    ):
        raise MediaRefusalError(f"{what} was refused ({finish_reason})")
    message = getattr(choice, "message", None)
    if message is None:
        raise MediaRefusalError(f"{what} returned no message")
    if getattr(message, "refusal", None):
        raise MediaRefusalError(f"{what} returned a refusal")
    return (getattr(message, "content", None) or "").strip()


def _check_media_arrived(
    response: object, *, modality: str, prompt: str, what: str,
) -> None:
    """Fail closed when usage shows audio or video was silently dropped before the model saw it."""
    min_media = _MIN_MEDIA_PROMPT_TOKENS.get(modality)
    if min_media is None:
        return
    usage = getattr(response, "usage", None)
    details = getattr(usage, "prompt_tokens_details", None)
    if details is not None:
        detail_count = getattr(details, f"{modality}_tokens", None)
        if isinstance(detail_count, int) and detail_count > 0:
            return
    prompt_tokens = getattr(usage, "prompt_tokens", None)
    if not isinstance(prompt_tokens, int) or prompt_tokens <= 0:
        return
    # Strict lower bound on text tokens (~5 UTF-8 bytes/token never overestimates English or CJK).
    expected_min = len(prompt.encode("utf-8")) // 5 + min_media
    if prompt_tokens < expected_min:
        raise MediaPayloadDroppedError(
            f"{what} reported {prompt_tokens} prompt_tokens (< {expected_min} minimum for "
            f"{modality}); the endpoint appears to have dropped the media payload"
        )




class UnsupportedPayloadError(Exception):
    """Refuse unrepresentable media before dispatch so payload errors stay distinct from
    provider outages.
    """


def _content_block(
    top: str, subtype: str, data: bytes, data_uri: str
) -> dict[str, object]:
    """Select by modality and reject wildcards before sending mislabeled bytes."""
    if subtype == "*":
        raise UnsupportedPayloadError(f"{top}/* names no container a payload can declare")
    if top == "image":
        return {"type": "image_url", "image_url": {"url": data_uri}}
    if top == "audio":
        fmt = _AUDIO_FORMATS.get(subtype)
        if fmt is None:
            raise UnsupportedPayloadError(f"no input_audio format for audio/{subtype}")
        return {
            "type": "input_audio",
            # Raw base64, NOT a data URI — `input_audio` carries the bytes and
            # the container separately, which is why the format table exists.
            "input_audio": {"data": base64.b64encode(data).decode("ascii"), "format": fmt},
        }
    if top == "video":
        return {"type": "video_url", "video_url": {"url": data_uri}}
    raise UnsupportedPayloadError(f"no content block for {top}/{subtype}")


def vision_waves(
    *, windows: int, concurrency: int = VISION_WINDOW_CONCURRENCY
) -> int:
    """Count sequential waves because concurrent windows share elapsed time. Single-view reads
    and synthesis each use one wave.
    """
    # Use integer ceiling division because floating-point rounding can miscount waves at large
    # sizes.
    return -(-max(1, windows) // max(1, concurrency))


def derive_vision_timeout(
    *, loop_timeout_seconds: float, configured: float, waves: int
) -> float:
    """Divide the loop's vision share by sequential waves to leave time for text turns.
    Tool-call quotas cannot serve as divisors because concurrent invocations overlap.
    """
    per_call = loop_timeout_seconds * VISION_LOOP_SHARE / max(1, waves)
    return min(configured, per_call) if configured > 0 else per_call


@dataclass(frozen=True)
class VisionResult:
    """False availability signals a failed reading. Keep detailed causes for metrics and
    diagnostics.
    """

    available: bool
    description: str = ""
    reason: str = ""


class VisionClient:
    """Bound each description request. Check the registry cache first so a hit also skips blob
    decryption.
    """

    def __init__(
        self,
        *,
        client: AsyncOpenAI,
        model: str,
        max_tokens: int,
        reasoning_effort: str,
        max_bytes: int,
        timeout_seconds: float,
        loop_timeout_seconds: float,
        direct_clients: Mapping[str, AsyncOpenAI] | None = None,
        span_recorder: VisionSpanRecorder | None = None,
    ) -> None:
        self._client = client
        self._span_recorder = span_recorder
        # Named provider → its configured client. Only providers selected by a live
        # describer with a resolved key appear here; an absent provider fails closed.
        self._direct_clients = dict(direct_clients or {})
        self._model = model
        self._max_tokens = max_tokens
        self._reasoning_effort = reasoning_effort
        self._max_bytes = max_bytes
        # Store timeout inputs because the number of windows becomes known only after cutting
        # the requested video.
        self._configured = timeout_seconds
        self._loop_timeout = loop_timeout_seconds

    @property
    def reasoning_effort(self) -> str:
        """The effort every describe call is made at — part of what a cached
        video reading depends on (`VideoReadingKey.reading_digest`)."""
        return self._reasoning_effort

    def _call_timeout(self, windows: int | None) -> float:
        """Derive the ceiling per request. None selects a single-view read."""
        derived = derive_vision_timeout(
            loop_timeout_seconds=self._loop_timeout,
            configured=self._configured,
            waves=vision_waves(windows=1 if windows is None else windows),
        )
        left = seconds_left()
        if left is None:
            return derived
        # Reads in separate turns of one loop add up, so each takes a share of what is left.
        return min(derived, left * VISION_LOOP_SHARE)

    async def describe(
        self, *, data: bytes, media_type: str, prompt: str = "", model: str = "",
        provider: str = "", max_bytes: int | None = None,
        windows: int | None = None,
    ) -> VisionResult:
        """Return a reading or unavailable under one shared timeout policy because independent
        client budgets could exceed the turn.
        """
        # Parse MIME once for both prompt and payload because disagreement would ask the wrong
        # question for the supplied bytes.
        top, subtype = parse_media_type(media_type)
        prompt = prompt or DESCRIBE_PROMPTS.get(top, _PROMPT)
        ceiling = self._max_bytes if max_bytes is None else max_bytes
        if len(data) > ceiling:
            log.warning(
                "vision blob %d bytes over the %d ceiling — not sent",
                len(data), ceiling,
            )
            return VisionResult(available=False, reason="too_large")
        try:
            data_uri = f"data:{top}/{subtype};base64,{base64.b64encode(data).decode('ascii')}"
            block = _content_block(top, subtype, data, data_uri)
        except UnsupportedPayloadError as exc:
            log.warning("vision payload not buildable: %s", exc)
            return VisionResult(available=False, reason="unsupported_payload")
        timeout = self._call_timeout(windows)
        try:
            # The whole retry loop is inside ONE wait_for, so even two attempts
            # cannot push the total past the derived ceiling (< the loop's own).
            text = await asyncio.wait_for(
                self._describe_with_retry(
                    block=block, prompt=prompt, model=model, provider=provider, modality=top,
                ),
                timeout=timeout,
            )
        except TimeoutError:
            log.warning("vision call did not answer within %.1fs", timeout)
            return VisionResult(available=False, reason="timeout")
        except MediaRefusalError as exc:
            log.warning("vision call refused: %s", exc)
            return VisionResult(available=False, reason="refused")
        except MediaPayloadDroppedError as exc:
            log.warning("vision call dropped payload: %s", exc)
            return VisionResult(available=False, reason="media_dropped")
        except Exception:
            log.exception("vision call failed")
            return VisionResult(available=False, reason="error")
        if not text:
            # A 200 with an empty message is not a description — treat it as a
            # failure to answer, never as "the image was blank".
            log.warning("vision call returned no text")
            return VisionResult(available=False, reason="error")
        return VisionResult(available=True, description=text)

    async def complete(self, *, prompt: str, text: str, model: str = "") -> str:
        """Run text synthesis as one wave under the same client ceiling because a separate
        timeout could outlast the loop.
        """
        request_model = model or self._model
        # The text is untrusted, so it rides in its own message and reads as data, not as prompt.
        request_messages = [
            {"role": "user", "content": prompt},
            {"role": "user", "content": text},
        ]
        span = self._span_start(messages=[
            {"role": "user", "content": [{"text": prompt}]},
            {"role": "user", "content": [{"text": text}]},
        ], model_id=request_model, provider="")
        started = asyncio.get_running_loop().time()
        try:
            response = await asyncio.wait_for(
                self._client.chat.completions.create(
                    model=request_model,
                    max_tokens=self._max_tokens,
                    messages=cast(Any, request_messages),
                    extra_body={"reasoning_effort": self._reasoning_effort},
                ),
                timeout=self._call_timeout(None),
            )
            content = _checked(response, what="the text-only vision call")
        except BaseException as exc:
            # BaseException, not Exception: `wait_for` cancels this await with
            # CancelledError bypasses Exception; validate choices inside this
            # boundary too so malformed responses also close the span.
            self._span_fail(span, exc)
            raise
        self._span_finish(
            span, response=response,
            content=content,
            provider="",
            latency_seconds=asyncio.get_running_loop().time() - started,
        )
        return content

    def _span_start(
        self, *, messages: list[dict[str, object]], model_id: str, provider: str,
        job: UsageJob = "looking",
    ) -> object | None:
        """Keep tracing optional because recorder failure must not block a description."""
        if self._span_recorder is None:
            return None
        try:
            return self._span_recorder.start(
                messages=messages, model_id=model_id, provider=provider, job=job,
            )
        except Exception:
            log.debug("vision span not opened; continuing untraced", exc_info=True)
            return None

    def _span_finish(
        self, span: object | None, *, response: object, content: str,
        provider: str, latency_seconds: float,
    ) -> None:
        """Record the served model alongside the alias and leave missing usage unknown."""
        if span is None or self._span_recorder is None:
            return
        try:
            usage = getattr(response, "usage", None)
            choices = getattr(response, "choices", None) or []
            self._span_recorder.finish(
                span, content=content,
                finish_reason=str(getattr(choices[0], "finish_reason", "") or ""),
                input_tokens=getattr(usage, "prompt_tokens", None),
                output_tokens=getattr(usage, "completion_tokens", None),
                total_tokens=getattr(usage, "total_tokens", None),
                latency_seconds=latency_seconds,
                response_model=str(getattr(response, "model", "") or ""),
                provider=provider, cached_tokens=cached_prompt_tokens(usage),
            )
        except Exception:
            log.debug("vision span not closed; call already answered", exc_info=True)

    def _span_fail(self, span: object | None, exc: BaseException) -> None:
        if span is None or self._span_recorder is None:
            return
        try:
            self._span_recorder.fail(span, error=exc)
        except Exception:
            log.debug("vision span error not recorded", exc_info=True)

    async def _describe_with_retry(
        self, *, block: dict[str, object], prompt: str, model: str = "",
        provider: str = "", modality: str = "",
    ) -> str:
        last_exc: Exception = RuntimeError("vision retry loop did not run")
        for attempt in range(2):
            try:
                return await self._create(block, prompt, model, provider, modality)
            except (ValueError, MediaRefusalError, MediaPayloadDroppedError) as exc:
                # Deterministic gap, refusal, or dropped payload — retrying cannot heal it.
                last_exc = exc
                log.warning("vision attempt %d failed: %s", attempt + 1, exc)
                break
            except Exception as exc:  # noqa: BLE001 — retried once, then re-raised
                last_exc = exc
                log.warning("vision attempt %d failed: %s", attempt + 1, exc)
        raise last_exc

    async def _create(
        self, block: dict[str, object], prompt: str, model: str = "",
        provider: str = "", modality: str = "",
    ) -> str:
        # Require the selected transport because a fallback to another endpoint can silently
        # discard media blocks while preserving the model name.
        client = self._client
        if provider:
            direct = self._direct_clients.get(provider)
            if direct is None:
                raise ValueError(
                    f"provider {provider!r} requested but no direct client injected"
                )
            client = direct
        request_model = model or self._model
        # Record the prompt and media presence. Omit the base64 payload because it repeats a
        # large body in the trace.
        span = self._span_start(messages=[{
            "role": "user",
            "content": [
                {"text": prompt},
                {"text": "[media payload omitted from trace — bytes not exported]"},
            ],
        }], model_id=request_model, provider=provider,
            job=_JOB_OF_KIND.get(modality, "looking"))
        started = asyncio.get_running_loop().time()
        try:
            response = await client.chat.completions.create(
                model=request_model,
                max_tokens=self._max_tokens,
                # The SDK's TypedDict union cannot narrow a modality-dependent dictionary even
                # though the gateway accepts its JSON shape.
                messages=[
                    {  # type: ignore[list-item,misc]
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            block,
                        ],
                    }
                ],
                # Pass reasoning effort in the request body because installed SDK signatures can
                # omit the keyword.
                extra_body={"reasoning_effort": self._reasoning_effort},
            )
            content = _checked(response, what="the vision read")
            _check_media_arrived(
                response, modality=modality, prompt=prompt, what="the vision read",
            )
        except BaseException as exc:
            # BaseException, not Exception: an outer `wait_for` cancellation is
            # CancelledError bypasses Exception; validate choices inside this
            # boundary too so malformed responses also close the span.
            self._span_fail(span, exc)
            raise
        self._span_finish(
            span, response=response,
            content=content,
            provider=provider,
            latency_seconds=asyncio.get_running_loop().time() - started,
        )
        return content
