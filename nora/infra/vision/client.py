"""The MiMo-V2.5 vision call — a raw `chat.completions.create` under its OWN timeout and byte
ceiling
(DEC-56, the READ half of media custody).
`derive_vision_timeout` below caps this call at a fixed fraction of the loop timeout DIVIDED BY THE
WAVES one invocation awaits in sequence, so a slow or hung MiMo becomes THIS tool's `unavailable`
inside the turn instead — the same discipline `factory.build_retry_policy` applies to its
backoff."""

from __future__ import annotations

import asyncio
import base64
import logging
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol, cast

import httpx
from openai import AsyncOpenAI, DefaultAsyncHttpxClient

from nora.domain.media import parse_media_type
from nora.domain.turn_deadline import seconds_left

log = logging.getLogger("nora.vision")


class VisionSpanRecorder(Protocol):
    """The model-span seam (ADR 0034): this module is below `nora.obs` and `nora.agent` in the
    layered
    contract, so it cannot reach `nora.agent.telemetry` itself.
    A span opened by `start` is OPAQUE here — this module only passes it back to `finish`/`fail`,
    which is what keeps a strands-owned span out of a strands-free layer."""

    def start(
        self, *, messages: list[dict[str, object]],
        model_id: str, provider: str,
    ) -> object: ...
    def finish(self, span: object, *, content: str, finish_reason: str,
               input_tokens: int | None = None, output_tokens: int | None = None,
               total_tokens: int | None = None, latency_seconds: float | None = None,
               response_model: str = "", provider: str = "") -> None: ...
    def fail(self, span: object, *, error: BaseException) -> None: ...

# How much of the loop's own timeout one vision call may spend.
# A fraction < 1 is what MAKES the derived ceiling provably shorter than the loop's
# `asyncio.wait_for`, so a hung MiMo can never become the loop's silent `invocation_timeout`.
VISION_LOOP_SHARE = 0.6

# Shared with the bounded batches in read_video_windows.
VISION_WINDOW_CONCURRENCY = 3

#: Whole-read budget: two per-call ceilings permit a timed-out window recovery.
#: Per-call, turn and look deadlines can only shorten the time available.
VIDEO_READ_SECONDS = 240.0

# Authored, fixed, and small — never model-supplied. The description it asks for
# is untrusted egress, screened by the tool on every serve.
_PROMPT = "Describe this image. If it contains text in it, transcribe that text."

# One authored prompt per modality.
# AUTHORED and never model-supplied, for the same reason `_PROMPT` above is: what comes back is
# untrusted egress, screened by the tool on every serve.
DESCRIBE_PROMPTS = {
    "image": _PROMPT,
    # Speech is transcribed (DEC-197).
    # DEC-114 clause (3) once judged a verbatim transcript a materially larger R-18/R-28 egress
    # surface than a caption: the only screen is `scan_identifiers`, which does NOT catch a bare
    # local number, a spaced E.164 number, an address, or a number said as words, and people say
    # all four aloud.
    "audio": (
        "Say what this audio is about — the tone, and who is speaking if that "
        "is clear — and transcribe what is said, in the language it is spoken "
        "in. Leave out any phone number, ID number or account number you hear. "
        "If nothing is audible, say so."
    ),
    # What HAPPENS, plus on-screen text, plus what is SAID (the video path keeps the audio
    # track, DEC-197), under the same identity-number request as `audio` above.
    "video": (
        "Describe what happens in this video, and transcribe any text on screen. "
        "If people speak, transcribe what they say, in the language they speak "
        "it, and leave out any phone number, ID number or account number."
    ),
}


# OpenCode Go's own endpoint refuses a request without this header: `400
# {"type":"MissingSessionID", ...}`.
# The value is an opaque per-request routing id — NOT a secret and NOT a conversation id, so
# nothing about the room leaks into it.
OPENCODE_SESSION_HEADER = "x-opencode-session"


async def _stamp_opencode_session(request: httpx.Request) -> None:
    """A FRESH session id on every request, unless one is already set.
    Fresh-per-request is the only shape that was measured (`ses_<uuid4hex>`, one per call); whether
    a stable id would buy routing affinity is unverified, so this does not guess at it."""
    if OPENCODE_SESSION_HEADER not in request.headers:
        request.headers[OPENCODE_SESSION_HEADER] = f"ses_{uuid.uuid4().hex}"


def opencode_go_http_client() -> DefaultAsyncHttpxClient:
    """The transport OpenCode Go's direct describer lane is built on.
    A request hook rather than a `describe()` argument, deliberately: the header is a property of
    the TRANSPORT, and `describe`'s whole design is that the modality picks the transport."""
    return DefaultAsyncHttpxClient(event_hooks={"request": [_stamp_opencode_session]})


# MIME subtype → the token `input_audio.format` takes.
# NOT the same vocabulary: the API names a container in its own short form, so `audio/mpeg` is
# `mp3`, and a subtype absent from this table is a payload we CANNOT BUILD rather than one to
# guess a token for (`unsupported_payload`, before any request).
_AUDIO_FORMATS = {
    "wav": "wav", "x-wav": "wav", "wave": "wav", "vnd.wave": "wav",
    "mpeg": "mp3", "mp3": "mp3", "mpeg3": "mp3", "x-mpeg-3": "mp3",
    "mp4": "m4a", "x-m4a": "m4a", "aac": "aac", "aacp": "aac",
    "ogg": "ogg", "opus": "opus", "webm": "webm", "flac": "flac", "x-flac": "flac",
}


def _checked(response: object, *, what: str) -> str:
    """The completion's text, or a raise — never a silently truncated body.
    A raw `chat.completions.create` does not raise on a cut-off the way a Strands agent's
    `MaxTokensReachedException` does: it returns `finish_reason="length"` with a body that stops
    mid-sentence."""
    choice = response.choices[0]                              # type: ignore[attr-defined]
    if choice.finish_reason == "length":
        raise ValueError(
            f"{what} was cut off at max_tokens — a truncated description "
            f"reads exactly like a complete one, so it is unavailable, not short"
        )
    return (choice.message.content or "").strip()




class UnsupportedPayloadError(Exception):
    """This modality's bytes cannot be put in a content block we can name.
    Raised BEFORE the request, so an unbuildable payload is `unavailable` with its own reason rather
    than a 400 arriving as an indistinguishable `error` after a doomed round trip — the same
    fail-closed argument the byte ceiling makes one level up."""


def _content_block(
    top: str, subtype: str, data: bytes, data_uri: str
) -> dict[str, object]:
    """The one content block this modality's bytes belong in.
    A WILDCARD subtype is refused here, before any request."""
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
    """How many model calls ONE invocation must await IN SEQUENCE.
    The serial factor, and the only one that adds up in wall clock."""
    # INTEGER ceiling division, not `ceil(a / b)`.
    # The float form is off by one for `windows` above 2**53 (float division loses the low bit:
    # 2**53 + 1 returns 2**53) and raises `OverflowError` for a huge `windows`.
    return -(-max(1, windows) // max(1, concurrency))


def derive_vision_timeout(
    *, loop_timeout_seconds: float, configured: float, waves: int
) -> float:
    """The per-call vision ceiling: small enough that the `waves` one invocation runs in sequence
    stay
    under the loop's `wait_for`, leaving headroom for the text turns.
    Derived from `llm.timeout_seconds` AND the wave count, never configured beside them (the
    `factory.build_retry_policy` argument): the invariant that matters — `waves * derived <= loop *
    VISION_LOOP_SHARE < loop` — is one nobody can violate if it is never written down twice."""
    per_call = loop_timeout_seconds * VISION_LOOP_SHARE / max(1, waves)
    return min(configured, per_call) if configured > 0 else per_call


@dataclass(frozen=True)
class VisionResult:
    """One MiMo describe attempt.
    `reason` is for the `{status}` distinction and the log line, never for a caller to branch on
    beyond that: `too_large` (over the byte ceiling), `timeout` (did not answer inside the derived
    ceiling), `error` (transport, or an answer this reader could not read)."""

    available: bool
    description: str = ""
    reason: str = ""


class VisionClient:
    """Describe one image's bytes through MiMo, under a fixed budget.
    The description CACHE is not here — it lives on the registry and is checked by the tool before
    this client is ever called, so a cache hit skips the blob decrypt too."""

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
        # Provider name → its DIRECT client (`"kimi"`, `"opencode-go"`).
        # Only the lanes some describer selects AND whose key resolved are here — an absent
        # provider is the wiring gap `_create` refuses on.
        self._direct_clients = dict(direct_clients or {})
        self._model = model
        self._max_tokens = max_tokens
        self._reasoning_effort = reasoning_effort
        self._max_bytes = max_bytes
        # The derivation's INPUTS, not its result.
        # The divisor is the window count, which `cut_video` only produces per request — long
        # after this object is built (`composition.py`) — so the client holds `configured` and
        # the loop ceiling and derives per call below.
        self._configured = timeout_seconds
        self._loop_timeout = loop_timeout_seconds

    @property
    def reasoning_effort(self) -> str:
        """The effort every describe call is made at — part of what a cached
        video reading depends on (`VideoReadingKey.reading_digest`)."""
        return self._reasoning_effort

    def _call_timeout(self, windows: int | None) -> float:
        """This call's ceiling, derived HERE and nowhere else.
        Single-sourced on purpose: the invariant `derive_vision_timeout` proves is one nobody can
        violate if it is never written down twice."""
        derived = derive_vision_timeout(
            loop_timeout_seconds=self._loop_timeout,
            configured=self._configured,
            waves=vision_waves(windows=1 if windows is None else windows),
        )
        left = seconds_left()
        if left is None:
            return derived
        return min(derived, left * VISION_LOOP_SHARE)

    async def describe(
        self, *, data: bytes, media_type: str, prompt: str = "", model: str = "",
        provider: str = "omniroute", max_bytes: int | None = None,
        windows: int | None = None,
    ) -> VisionResult:
        """MiMo's sentence about `data`, or an unavailable result.
        Never raises."""
        # An unset prompt resolves from the blob's OWN MIME type, so the modality picks its
        # question without any caller having to know the table.
        # ONE parse, shared by the prompt and the payload — `parse_media_type` is the module
        # that owns this (RFC 6838: parameters stripped, case normalised, unregistered top-level
        # types rejected).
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
                    block=block, prompt=prompt, model=model, provider=provider,
                ),
                timeout=timeout,
            )
        except TimeoutError:
            log.warning("vision call did not answer within %.1fs", timeout)
            return VisionResult(available=False, reason="timeout")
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
        """One TEXT-only call on this same client, connection and ceiling.
        It is ONE call, so it is one wave — the synthesis happens after the window run has already
        finished, never alongside it."""
        request_model = model or self._model
        request_messages = [
            {"role": "user", "content": prompt},
            {"role": "user", "content": text},
        ]
        span = self._span_start(messages=[
            {"role": "user", "content": [{"text": prompt}]},
            {"role": "user", "content": [{"text": text}]},
        ], model_id=request_model, provider="omniroute")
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
            # BaseException, not Exception: `wait_for` cancels this await with CancelledError
            # bypasses Exception; validate choices inside this boundary too so malformed
            # responses also close the span.
            self._span_fail(span, exc)
            raise
        self._span_finish(
            span, response=response,
            content=content,
            provider="omniroute",
            latency_seconds=asyncio.get_running_loop().time() - started,
        )
        return content

    def _span_start(
        self, *, messages: list[dict[str, object]], model_id: str, provider: str,
    ) -> object | None:
        """Open the model-invoke span for one request, or `None` untraced.
        Never load-bearing — the same rule every instrument in this codebase holds: a broken
        recorder must not break a describe."""
        if self._span_recorder is None:
            return None
        try:
            return self._span_recorder.start(
                messages=messages, model_id=model_id, provider=provider,
            )
        except Exception:
            log.debug("vision span not opened; continuing untraced", exc_info=True)
            return None

    def _span_finish(
        self, span: object | None, *, response: object, content: str,
        provider: str, latency_seconds: float,
    ) -> None:
        """Close the span with what the response actually said: finish_reason, usage (absent stays
        absent —
        never a zero, per `end_raw_model_span`), and the SERVED model beside the requested alias."""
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
                provider=provider,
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
        provider: str = "omniroute",
    ) -> str:
        last_exc: Exception = RuntimeError("vision retry loop did not run")
        for attempt in range(2):
            try:
                return await self._create(block, prompt, model, provider)
            except ValueError as exc:  # deterministic wiring gap — retrying
                last_exc = exc          # cannot heal it (a direct lane with no
                log.warning("vision attempt %d failed: %s", attempt + 1, exc)
                break
            except Exception as exc:  # noqa: BLE001 — retried once, then re-raised
                last_exc = exc
                log.warning("vision attempt %d failed: %s", attempt + 1, exc)
        raise last_exc

    async def _create(
        self, block: dict[str, object], prompt: str, model: str = "",
        provider: str = "omniroute",
    ) -> str:
        # `provider` picks the TRANSPORT, not the model.
        # A direct-lane request whose client was not injected is a wiring gap — the caller has
        # asked for a provider the composition root did not build (or whose key did not resolve)
        # — and answering `unavailable` is the honest fail-closed shape (R-27).
        client = self._client
        if provider != "omniroute":
            direct = self._direct_clients.get(provider)
            if direct is None:
                raise ValueError(
                    f"provider {provider!r} requested but no direct client injected"
                )
            client = direct
        request_model = model or self._model
        # The span's input records the prompt and the fact that a media payload was sent — never
        # the payload itself: a base64 data URI is exactly the "huge repeated body" the content
        # policy omits, and the omission is recorded rather than silent.
        span = self._span_start(messages=[{
            "role": "user",
            "content": [
                {"text": prompt},
                {"text": "[media payload omitted from trace — bytes not exported]"},
            ],
        }], model_id=request_model, provider=provider)
        started = asyncio.get_running_loop().time()
        try:
            response = await client.chat.completions.create(
                model=request_model,
                max_tokens=self._max_tokens,
                # `type: ignore[list-item]` — the content block is built per modality by
                # `_content_block`, so its shape is a union the SDK's TypedDicts cannot narrow
                # from a plain dict.
                # The gateway reads the JSON; the stub is not the contract (same argument as
                # `extra_body` below).
                messages=[
                    {  # type: ignore[list-item,misc]
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            block,
                        ],
                    }
                ],
                # MiMo reads reasoning effort as a top-level body field.
                # Passed via extra_body rather than a typed kwarg so this call does not depend
                # on the installed openai SDK carrying `reasoning_effort` in its signature — the
                # gateway reads the JSON, not the Python stub.
                extra_body={"reasoning_effort": self._reasoning_effort},
            )
            content = _checked(response, what="the vision read")
        except BaseException as exc:
            # BaseException, not Exception: an outer `wait_for` cancellation is CancelledError
            # bypasses Exception; validate choices inside this boundary too so malformed
            # responses also close the span.
            self._span_fail(span, exc)
            raise
        self._span_finish(
            span, response=response,
            content=content,
            provider=provider,
            latency_seconds=asyncio.get_running_loop().time() - started,
        )
        return content
