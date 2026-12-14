"""Map provider names to image adapters. For an unknown provider return None so startup can
continue with a warning and the tool reports unavailable.
"""

from __future__ import annotations

from pathlib import Path

from nora.domain.ports import ImageGenerator
from nora.infra.google.cloud_auth import GoogleCloudCredentials, VertexTokenProvider

from .openai_api_adapter import OPENAI_API_BASE_URL, OpenAIImageGenerator
from .openai_codex_adapter import CODEX_BASE_URL, OpenAICodexImageGenerator
from .openai_codex_oauth import OpenAICodexOAuth
from .vertex_adapter import VertexImageGenerator
from .xai_adapter import XAI_API_BASE, XaiImageGenerator
from .xai_oauth import XaiOAuth


def build_image_generator(
    *,
    provider: str,
    refresh_token: str = "",
    state_file: Path | None = None,
    oauth: XaiOAuth | OpenAICodexOAuth | None = None,
    model: str = "grok-imagine-image",
    quality_model: str = "grok-imagine-image-quality",
    timeout_seconds: float = 90.0,
    responses_model: str = "gpt-5.5",
    standard_quality: str = "medium",
    high_quality: str = "high",
    max_reference_images: int | None = None,
    api_key: str = "",
    base_url: str | None = None,
    max_gif_frames: int = 0,
    cloud_credentials: VertexTokenProvider | GoogleCloudCredentials | None = None,
    location: str = "global",
) -> ImageGenerator | None:
    """Share the live OAuth lane with keepalive so refreshes use one lock. Return None on
    missing credentials or an unknown provider so the tool reports unavailable.
    """
    if provider == "vertex":
        if cloud_credentials is None:
            return None
        return VertexImageGenerator(
            credentials=cloud_credentials,
            model=model,
            quality_model=quality_model,
            location=location,
            timeout_seconds=timeout_seconds,
            max_reference_images=max_reference_images,
        )
    if provider == "openai":
        if not api_key:
            return None
        return OpenAIImageGenerator(
            api_key=api_key,
            base_url=base_url if base_url is not None else OPENAI_API_BASE_URL,
            model=model,
            standard_quality=standard_quality,
            high_quality=high_quality,
            timeout_seconds=timeout_seconds,
            max_reference_images=max_reference_images,
            max_gif_frames=max_gif_frames,
        )
    if provider == "openai_codex":
        # `refresh_token` is the BOOTSTRAP token from `.env`; the live,
        # rotating one is kept in `state_file` (openai_codex_oauth).
        codex = oauth if isinstance(oauth, OpenAICodexOAuth) else None
        if codex is None:
            if not refresh_token or state_file is None:
                return None
            codex = OpenAICodexOAuth(
                bootstrap_refresh_token=refresh_token, state_file=state_file,
            )
        return OpenAICodexImageGenerator(
            oauth=codex,
            base_url=base_url if base_url is not None else CODEX_BASE_URL,
            model=model,
            responses_model=responses_model,
            standard_quality=standard_quality,
            high_quality=high_quality,
            timeout_seconds=timeout_seconds,
            max_reference_images=max_reference_images,
            max_gif_frames=max_gif_frames,
        )
    if provider == "xai":
        lane = oauth if isinstance(oauth, XaiOAuth) else None
        if lane is None:
            if not refresh_token or state_file is None:
                return None
            lane = XaiOAuth(
                refresh_token=refresh_token,
                state_file=state_file,
                timeout_seconds=timeout_seconds,
            )
        return XaiImageGenerator(
            oauth=lane,
            base_url=base_url if base_url is not None else XAI_API_BASE,
            model=model,
            quality_model=quality_model,
            timeout_seconds=timeout_seconds,
            max_reference_images=max_reference_images,
        )
    # Leave generation unavailable on unknown providers because this optional adapter must not
    # prevent startup.
    return None


__all__ = [
    "OpenAICodexImageGenerator",
    "OpenAICodexOAuth",
    "OpenAIImageGenerator",
    "VertexImageGenerator",
    "XaiImageGenerator",
    "XaiOAuth",
    "build_image_generator",
]
