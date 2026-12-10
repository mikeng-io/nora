"""Image generation provider factory — the only place that maps a
`[image_gen].provider` name to a concrete `ImageGenerator` implementation.

DEC-137: the port is provider-agnostic; the composition root asks for a
named provider and this module answers: `xai` (DEC-137), `openai_codex`
(DEC-304) or `openai`, the platform API on a key. Any other `provider` value degrades to
None (M6): the `generate_image` tool answers `unavailable` with
a composition-side warning, exactly like an unset token — never a raise at
boot and never a guessed provider.
"""

from __future__ import annotations

from pathlib import Path

from nora.domain.ports import ImageGenerator
from nora.infra.google.cloud_auth import GoogleCloudCredentials, VertexTokenProvider

from .openai_api_adapter import OpenAIImageGenerator
from .openai_codex_adapter import OpenAICodexImageGenerator
from .openai_codex_oauth import OpenAICodexOAuth
from .vertex_adapter import VertexImageGenerator
from .xai_adapter import XaiImageGenerator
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
    max_gif_frames: int = 0,
    cloud_credentials: VertexTokenProvider | GoogleCloudCredentials | None = None,
    location: str = "global",
) -> ImageGenerator | None:
    """Build the `ImageGenerator` the config selects.

    Pass an existing `oauth` (the process-lifetime lane the keepalive also
    holds, DEC-308: one refresh lock) OR a fresh `refresh_token` +
    `state_file` (for the CLI / one-shot paths). The `openai` lane takes an
    `api_key` instead.
    Returns None when the lane cannot be constructed (empty token, or an
    unknown provider — the honest wiring-gap state the tool answers
    `unavailable` for, never a crash and never a guessed provider). M6: an
    unknown provider name degrades to None with a composition-side warning,
    matching the weather/presence lanes, instead of raising at boot.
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
            model=model,
            quality_model=quality_model,
            timeout_seconds=timeout_seconds,
            max_reference_images=max_reference_images,
        )
    # M6 (Kimi audit): an unknown provider must DEGRADE, not crash the
    # production daemon at boot — the same fail-soft posture every sibling
    # lane (weather, presence) takes. A typo'd `provider = "foo"` now leaves
    # the `generate_image` tool answering `unavailable` with a logged
    # warning, instead of ValueError taking down the whole agent. The
    # composition root logs the warning (it owns the config context).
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
