"""Google Cloud Vertex AI image generation adapter (Gemini / Nano Banana).

Supports stills and up to 14 custody-resolved reference images over
`:generateContent`, re-encoding references to strip metadata before upload
and failing closed to three-state `ImageResult` outcomes.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from collections.abc import Sequence
from io import BytesIO
from typing import Any, Literal

import httpx
from PIL import Image, ImageOps

from nora.domain.ports import (
    ImageReference,
    ImageResult,
    ImageSize,
    ReferenceResolver,
)
from nora.domain.usage import measured
from nora.infra.google.cloud_auth import (
    CLOUD_PLATFORM_SCOPE,
    GoogleCloudAuthError,
    VertexTokenProvider,
    read_bounded_response,
    vertex_generate_content_url,
)

from .xai_adapter import _hex_handle, _reference_limit

log = logging.getLogger("nora.image_gen.vertex")

PROVIDER = "vertex"

#: Vertex AI Gemini image models document up to 14 reference images per request.
VERTEX_MAX_REFERENCE_IMAGES = 14

_MAX_REFERENCE_BYTES = 10 * 1024 * 1024
_MAX_TOTAL_REFERENCE_BYTES = 20 * 1024 * 1024
_MAX_REFERENCE_PIXELS = 12_000_000
_MAX_REFERENCE_DIM = 4096
_MAX_UPLOAD_DIM = 2048
_MAX_RESPONSE_BYTES = 24 * 1024 * 1024
_MAX_OUTPUT_IMAGE_BYTES = 16 * 1024 * 1024

_SUPPORTED_ASPECTS = frozenset({"1:1", "3:2", "2:3", "4:3", "3:4", "4:5", "5:4", "16:9", "9:16"})
_IMAGE_SIZE_BY_TIER = {"small": "1K", "medium": "1K", "large": "2K"}
_SAFETY_REASONS = frozenset({
    "SAFETY",
    "IMAGE_SAFETY",
    "PROHIBITED_CONTENT",
    "IMAGE_PROHIBITED_CONTENT",
    "BLOCKLIST",
    "RECITATION",
})
_SAFETY_TERMS = ("safety", "prohibited", "content_filter", "blocked")


def _sniff_image_media_type(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _strict_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _prepare_reference_image(raw: bytes) -> tuple[bytes, str] | str:
    """Validate, bound, and strip metadata from a still reference image."""
    if len(raw) > _MAX_REFERENCE_BYTES:
        return "reference_too_large"
    sniffed = _sniff_image_media_type(raw)
    if sniffed is None:
        return "reference_invalid"
    try:
        with Image.open(BytesIO(raw)) as img:
            if getattr(img, "is_animated", False):
                return "reference_invalid"
            if img.width <= 0 or img.height <= 0:
                return "reference_invalid"
            if (
                img.width > _MAX_REFERENCE_DIM
                or img.height > _MAX_REFERENCE_DIM
                or img.width * img.height > _MAX_REFERENCE_PIXELS
            ):
                return "reference_too_large"
            orientation = img.getexif().get(0x0112, 1)
            has_alpha = "A" in img.getbands() or "transparency" in img.info
            target_mode = "RGBA" if has_alpha else "RGB"
            if max(img.width, img.height) > _MAX_UPLOAD_DIM:
                img.thumbnail((_MAX_UPLOAD_DIM, _MAX_UPLOAD_DIM), Image.Resampling.LANCZOS)
            work: Image.Image = img
            if orientation in (2, 3, 4, 5, 6, 7, 8):
                work = ImageOps.exif_transpose(work)
            if work.mode != target_mode:
                converted = work.convert(target_mode)
                if work is not img:
                    work.close()
                work = converted
            clean = Image.new(target_mode, work.size)
            try:
                clean.paste(work)
                out = BytesIO()
                if sniffed == "image/jpeg" and target_mode == "RGB":
                    clean.save(out, format="JPEG", quality=92)
                    mime = "image/jpeg"
                else:
                    clean.save(out, format="PNG")
                    mime = "image/png"
                prepared = out.getvalue()
            finally:
                clean.close()
                if work is not img:
                    work.close()
    except Exception:  # noqa: BLE001 — any corrupt/unsupported image fails closed
        return "reference_invalid"
    if len(prepared) > _MAX_REFERENCE_BYTES:
        return "reference_too_large"
    return prepared, mime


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
        credentials: VertexTokenProvider,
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

    async def _build_reference_parts(
        self,
        refs: Sequence[ImageReference],
        reference_resolver: ReferenceResolver | None,
    ) -> list[dict[str, Any]] | ImageResult:
        if reference_resolver is None:
            return self._unavailable("no_reference_resolver")
        if len(refs) > self._max_refs:
            return ImageResult(
                status="nothing_found", reason="too_many_references", provider=self.provider,
            )
        parts: list[dict[str, Any]] = []
        total_bytes = 0
        for ref in refs:
            marker = _hex_handle(ref.marker_code)
            if len(marker) < 6:
                return ImageResult(
                    status="nothing_found", reason="bad_reference", provider=self.provider,
                )
            try:
                data = await reference_resolver(marker)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("vertex image_gen reference resolver raised")
                return self._unavailable("reference_error")
            if not data:
                return ImageResult(
                    status="nothing_found", reason="unknown_reference", provider=self.provider,
                )
            prepared = await asyncio.to_thread(_prepare_reference_image, data)
            if isinstance(prepared, str):
                return self._unavailable(prepared)
            clean_bytes, mime = prepared
            total_bytes += len(clean_bytes)
            if total_bytes > _MAX_TOTAL_REFERENCE_BYTES:
                return self._unavailable("reference_too_large")
            parts.append({
                "inlineData": {
                    "mimeType": mime,
                    "data": base64.b64encode(clean_bytes).decode("ascii"),
                }
            })
        return parts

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
            built = await self._build_reference_parts(refs, reference_resolver)
            if isinstance(built, ImageResult):
                return built
            parts.extend(built)
        parts.append({"text": prompt})

        gen_config: dict[str, Any] = {"responseModalities": ["IMAGE"]}
        if size is not None:
            img_cfg: dict[str, Any] = {"imageSize": _IMAGE_SIZE_BY_TIER[size.tier]}
            if size.aspect_ratio in _SUPPORTED_ASPECTS:
                img_cfg["aspectRatio"] = size.aspect_ratio
            gen_config["imageConfig"] = img_cfg

        payload: dict[str, Any] = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": gen_config,
        }
        chosen_model = self._quality_model if quality == "quality" else self._model
        try:
            url = vertex_generate_content_url(
                self._credentials.project_id,
                self._location,
                chosen_model,
                base_url=self._base_url,
            )
        except ValueError:
            log.warning("vertex image_gen endpoint config invalid")
            return self._unavailable("bad_config")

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
            with measured("drawing", chosen_model) as call:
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
                    body = await read_bounded_response(resp, _MAX_RESPONSE_BYTES)
                if status != 200 or body is None:
                    call.refused(status)
                else:
                    call.read(body, input="promptTokenCount",
                              output=("candidatesTokenCount", "thoughtsTokenCount"))
        except asyncio.CancelledError:
            raise
        except (TimeoutError, httpx.HTTPError) as exc:
            log.warning("vertex image_gen transport error (%s)", type(exc).__name__)
            return self._unavailable("down")

        if body is None:
            log.warning("vertex image_gen response exceeded %d-byte cap", _MAX_RESPONSE_BYTES)
            return self._unavailable("bad_response")
        if status == 200:
            return self._read_image(body, chosen_model)
        return self._classify_http_error(status, body, chosen_model)

    def _classify_http_error(self, status_code: int, body: bytes, model: str) -> ImageResult:
        try:
            parsed: object = json.loads(body)
        except ValueError:
            parsed = None
        err_status, err_msg = _error_summary(parsed)

        if status_code in (401, 403) or err_status in ("UNAUTHENTICATED", "PERMISSION_DENIED"):
            return self._unavailable("auth")
        if status_code == 429 or err_status == "RESOURCE_EXHAUSTED":
            reason = "quota" if "quota" in err_msg or "billing" in err_msg else "rate_limited"
            return self._unavailable(reason)
        if status_code in (400, 422) and any(term in err_msg for term in _SAFETY_TERMS):
            return ImageResult(status="nothing_found", reason="refused", provider=self.provider)
        if status_code in (400, 404, 422):
            log.warning(
                "vertex image_gen rejected (%s, HTTP %d, reason=bad_request)",
                model,
                status_code,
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
            prompt_tokens = _strict_int(usage.get("promptTokenCount"))
            cand_tokens = _strict_int(usage.get("candidatesTokenCount"))
            if prompt_tokens is not None or cand_tokens is not None:
                log.info(
                    "image_gen usage via vertex (%s): prompt_tokens=%s candidates_tokens=%s",
                    model,
                    prompt_tokens,
                    cand_tokens,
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
                if len(b64) > (_MAX_OUTPUT_IMAGE_BYTES * 4 // 3) + 8:
                    return self._unavailable("bad_response")
                try:
                    raw = base64.b64decode(b64, validate=True)
                except ValueError:
                    return self._unavailable("bad_response")
                if len(raw) > _MAX_OUTPUT_IMAGE_BYTES:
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
