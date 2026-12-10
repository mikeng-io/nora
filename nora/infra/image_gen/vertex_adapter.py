"""Google Cloud Vertex AI image generation adapter (Gemini / Nano Banana).

Supports stills and up to 14 custody-resolved reference images over
`:generateContent`, failing closed to three-state `ImageResult` outcomes.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from collections.abc import Sequence
from typing import Any, Literal, Protocol

import httpx

from nora.domain.ports import (
    ImageReference,
    ImageResult,
    ImageSize,
    ReferenceResolver,
)
from nora.infra.google.cloud_auth import CLOUD_PLATFORM_SCOPE, GoogleCloudAuthError

from .xai_adapter import _hex_handle, _reference_limit

log = logging.getLogger("nora.image_gen.vertex")

PROVIDER = "vertex"

#: Vertex AI Gemini image models document up to 14 reference images per request.
VERTEX_MAX_REFERENCE_IMAGES = 14

_SUPPORTED_ASPECTS = frozenset({"1:1", "3:2", "2:3", "4:3", "3:4", "4:5", "5:4", "16:9", "9:16"})
_SAFETY_REASONS = frozenset({
    "SAFETY",
    "IMAGE_SAFETY",
    "PROHIBITED_CONTENT",
    "IMAGE_PROHIBITED_CONTENT",
    "BLOCKLIST",
    "RECITATION",
})


class CloudTokenProvider(Protocol):
    """Minimal credential contract shared with `GoogleCloudCredentials`."""

    @property
    def project_id(self) -> str: ...

    async def access_token(self, *, scope: str = CLOUD_PLATFORM_SCOPE) -> str: ...


def _sniff_image_media_type(data: bytes) -> str | None:
    """Sniff magic bytes for image formats Vertex AI accepts/returns, or None."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _endpoint_url(project_id: str, location: str, model: str, *, base_url: str = "") -> str:
    if base_url:
        host = base_url.rstrip("/")
    elif location == "global":
        host = "https://aiplatform.googleapis.com"
    else:
        host = f"https://{location}-aiplatform.googleapis.com"
    return (
        f"{host}/v1/projects/{project_id}/locations/{location}"
        f"/publishers/google/models/{model}:generateContent"
    )


def _error_summary(parsed: object) -> tuple[str, str]:
    if not isinstance(parsed, dict):
        return "", ""
    err = parsed.get("error")
    if not isinstance(err, dict):
        return "", ""
    status = str(err.get("status") or "").upper()
    message = str(err.get("message") or "").lower()
    return status, message


class VertexImageGenerator:
    """Satisfies `nora.domain.ports.ImageGenerator` via Vertex AI `:generateContent`."""

    provider = PROVIDER
    max_gif_frames = 0

    def __init__(
        self,
        *,
        credentials: CloudTokenProvider,
        model: str = "gemini-3.1-flash-image",
        quality_model: str = "gemini-nano-banana-3",
        location: str = "global",
        timeout_seconds: float = 120.0,
        max_reference_images: int | None = None,
        base_url: str = "",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._credentials = credentials
        self._model = model
        self._quality_model = quality_model
        self._location = location.strip() or "global"
        self._timeout = httpx.Timeout(timeout_seconds)
        self._max_refs = _reference_limit(max_reference_images, VERTEX_MAX_REFERENCE_IMAGES)
        self._base_url = base_url
        self._transport = transport

    @property
    def max_reference_images(self) -> int:
        return self._max_refs

    def _unavailable(self, reason: str) -> ImageResult:
        return ImageResult(status="unavailable", reason=reason, provider=self.provider)

    async def generate(
        self,
        *,
        prompt: str,
        reference_images: Sequence[ImageReference] | None = None,
        size: ImageSize | None = None,
        quality: Literal["standard", "quality"] | None = None,
        reference_resolver: ReferenceResolver | None = None,
        gif_frames: int | None = None,
    ) -> ImageResult:
        if not prompt.strip():
            return ImageResult(
                status="nothing_found", reason="empty_prompt", provider=self.provider,
            )
        if gif_frames:
            return self._unavailable("no_gif")

        parts: list[dict[str, Any]] = []
        refs = reference_images or ()
        if refs:
            if reference_resolver is None:
                return self._unavailable("no_reference_resolver")
            if len(refs) > self._max_refs:
                return ImageResult(
                    status="nothing_found", reason="too_many_references", provider=self.provider,
                )
            for ref in refs:
                marker = _hex_handle(ref.marker_code)
                if len(marker) < 6:
                    return ImageResult(
                        status="nothing_found", reason="bad_reference", provider=self.provider,
                    )
                try:
                    data = await reference_resolver(marker)
                except Exception:
                    log.exception("vertex image_gen reference resolver raised")
                    data = None
                if not data:
                    return ImageResult(
                        status="nothing_found", reason="unknown_reference", provider=self.provider,
                    )
                mime = _sniff_image_media_type(data) or "image/png"
                parts.append({
                    "inlineData": {
                        "mimeType": mime,
                        "data": base64.b64encode(data).decode("ascii"),
                    }
                })
        parts.append({"text": prompt})

        gen_config: dict[str, Any] = {"responseModalities": ["IMAGE"]}
        if size is not None and size.aspect_ratio in _SUPPORTED_ASPECTS:
            gen_config["imageConfig"] = {"aspectRatio": size.aspect_ratio}

        payload: dict[str, Any] = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": gen_config,
        }
        chosen_model = self._quality_model if quality == "quality" else self._model
        url = _endpoint_url(
            self._credentials.project_id,
            self._location,
            chosen_model,
            base_url=self._base_url,
        )

        try:
            token = await self._credentials.access_token(scope=CLOUD_PLATFORM_SCOPE)
        except GoogleCloudAuthError as exc:
            log.warning("vertex image_gen auth failed: %s", exc.reason)
            return self._unavailable("auth" if exc.reason != "token_failed" else "down")
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("vertex image_gen token provider raised")
            return self._unavailable("down")

        try:
            async with httpx.AsyncClient(
                timeout=self._timeout,
                transport=self._transport,
            ) as client:
                resp = await client.post(
                    url,
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
        except asyncio.CancelledError:
            raise
        except (TimeoutError, httpx.HTTPError) as exc:
            log.warning("vertex image_gen transport error (%s)", type(exc).__name__)
            return self._unavailable("down")

        if resp.status_code == 200:
            return self._read_image(resp.content, chosen_model)

        try:
            parsed: object = json.loads(resp.content)
        except ValueError:
            parsed = None
        err_status, err_msg = _error_summary(parsed)

        if any(w in err_msg for w in ("safety", "prohibited", "blocked", "policy")):
            return ImageResult(status="nothing_found", reason="refused", provider=self.provider)
        if resp.status_code == 401 or err_status == "UNAUTHENTICATED":
            return self._unavailable("auth")
        if resp.status_code == 403 or err_status == "PERMISSION_DENIED":
            return self._unavailable("auth")
        if resp.status_code == 429 or err_status == "RESOURCE_EXHAUSTED":
            reason = "quota" if "quota" in err_msg or "billing" in err_msg else "rate_limited"
            return self._unavailable(reason)
        if resp.status_code in (400, 404, 422):
            log.warning(
                "vertex image_gen refused (%s, HTTP %d %s): %s",
                chosen_model, resp.status_code, err_status, err_msg[:200],
            )
            return self._unavailable("bad_request")
        return self._unavailable("down")

    def _read_image(self, body: bytes, model: str) -> ImageResult:
        try:
            response: Any = json.loads(body)
        except ValueError:
            return self._unavailable("bad_response")
        if not isinstance(response, dict):
            return self._unavailable("bad_response")

        usage = response.get("usageMetadata")
        if isinstance(usage, dict):
            log.info(
                "image_gen usage via vertex (%s): prompt_tokens=%s candidates_tokens=%s",
                model, usage.get("promptTokenCount"), usage.get("candidatesTokenCount"),
            )

        feedback = response.get("promptFeedback")
        if isinstance(feedback, dict):
            block = str(feedback.get("blockReason") or "").upper()
            if block in _SAFETY_REASONS:
                return ImageResult(status="nothing_found", reason="refused", provider=self.provider)

        candidates = response.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            return self._unavailable("no_image")

        for cand in candidates:
            if not isinstance(cand, dict):
                continue
            finish = str(cand.get("finishReason") or "").upper()
            if finish in _SAFETY_REASONS:
                return ImageResult(status="nothing_found", reason="refused", provider=self.provider)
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
                b64 = inline.get("data")
                if not isinstance(b64, str) or not b64:
                    continue
                try:
                    raw = base64.b64decode(b64, validate=True)
                except ValueError:
                    return self._unavailable("bad_response")
                media_type = _sniff_image_media_type(raw)
                if media_type is None:
                    return self._unavailable("bad_response")
                return ImageResult(
                    status="ok",
                    artifact=f"data:{media_type};base64,{b64}",
                    provider=self.provider,
                    raw=raw,
                    media_type=media_type,
                )
        return self._unavailable("no_image")

    async def health(self) -> bool:
        return bool(self._credentials.project_id)
