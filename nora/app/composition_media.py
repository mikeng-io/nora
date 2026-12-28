from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from openai import AsyncOpenAI

from nora.app.bridge_endpoints import bridge_endpoint
from nora.app.file_store import check_bucket, files_client, media_cipher
from nora.app.oauth_keepalive import KeepaliveTiming, KeptLane, OAuthKeepalive
from nora.app.startup import StartupError
from nora.config import Config, DescriberConfig
from nora.domain.connections import model_service
from nora.domain.ports import BlobStore, ImageGenerator
from nora.infra.blobs import FilesystemBlobStore, RustfsBlobStore
from nora.infra.blobs.cipher import BlobCipher
from nora.obs.metrics import Metrics
from nora.platform.bridge.client import BridgeMediaSource
from nora.platform.discord.media import DiscordMediaSource
from nora.platform.registry import MediaSourceRegistry
from nora.platform.signal.media import SignalMediaSource

"""Media describer and custody wiring helpers."""


log = logging.getLogger("nora.app.composition")


def _active_describer(cfg: Config, modality: str) -> DescriberConfig | None:
    """Return the describer when enabled and backed by its own model or `[model_routes.vision]`."""
    describer = cfg.media.describer_for(modality)
    if describer is None or not describer.enabled:
        return None
    vision_route = cfg.model_routes.get("vision")
    if describer.model or (
        modality == "image" and not describer.provider
        and vision_route is not None and vision_route.model
    ):
        return describer
    return None


def _describe_models(cfg: Config) -> dict[str, str]:
    """Modality → the model that describes it, for every modality that CAN."""
    resolved = {}
    vision_route = cfg.model_routes.get("vision")
    for modality in ("image", "audio", "video"):
        describer = _active_describer(cfg, modality)
        if describer is not None:
            if not describer.provider and vision_route is not None:
                resolved[modality] = cfg.endpoint("vision", describer.model)[2]
            else:
                resolved[modality] = describer.model
    return resolved


def _describe_providers(cfg: Config) -> dict[str, str]:
    """Modality → the named provider its describer uses, or empty for the default vision route."""
    resolved: dict[str, str] = {}
    for modality in ("image", "audio", "video"):
        describer = _active_describer(cfg, modality)
        if describer is not None:
            resolved[modality] = describer.provider
    return resolved


def _direct_describer_clients(cfg: Config) -> dict[str, AsyncOpenAI]:
    """Named provider → its client, for every `[providers.<name>]` a live describer selects."""
    from nora.agent.factory import create_client, provider_http_client

    clients: dict[str, AsyncOpenAI] = {}
    for name in sorted(set(_describe_providers(cfg).values()) & set(cfg.providers)):
        endpoint = cfg.providers[name]
        api_key = cfg.key_for(
            model_service(name), cfg.credentials.get(endpoint.api_key_env, ""))
        if not api_key:
            log.warning(
                "media describer provider %r has no configured credential — "
                "its modalities answer unavailable",
                name,
            )
            continue
        http_client = provider_http_client(session_header=endpoint.session_header)
        extra: dict[str, Any] = {"http_client": http_client} if http_client is not None else {}
        clients[name] = create_client(
            base_url=endpoint.base_url,
            api_key=api_key,
            default_headers=endpoint.headers,
            **extra,
        )
    return clients


def _describe_max_bytes(cfg: Config) -> dict[str, int]:
    """Modality → the byte ceiling ITS describer is allowed to send."""
    resolved: dict[str, int] = {}
    for modality in ("image", "audio", "video"):
        describer = _active_describer(cfg, modality)
        if describer is not None and describer.max_bytes:
            resolved[modality] = describer.max_bytes
    return resolved


def _vertex_image_generator(
    cfg: Config,
    environ: Mapping[str, str],
    *,
    cloud_credentials: Any = None,
) -> tuple[ImageGenerator | None, str, str]:
    from nora.infra.google.cloud_auth import load_google_cloud_credentials
    from nora.infra.image_gen import build_image_generator

    vertex_cfg = cfg.image_gen.vertex
    gcp_cfg = cfg.google_cloud
    token_env = gcp_cfg.credentials_env
    selected_token = environ.get(token_env, "")
    cloud_creds = (
        cloud_credentials
        if cloud_credentials is not None
        else load_google_cloud_credentials(gcp_cfg, environ, feature="image_gen")
    )
    generator = (
        build_image_generator(
            provider="vertex",
            cloud_credentials=cloud_creds,
            model=vertex_cfg.model,
            quality_model=vertex_cfg.quality_model,
            location=vertex_cfg.location or gcp_cfg.location,
            timeout_seconds=vertex_cfg.timeout_seconds,
            max_reference_images=vertex_cfg.max_reference_images,
        )
        if cloud_creds is not None
        else None
    )
    return generator, token_env, selected_token


def _image_gen_wiring(
    cfg: Config,
    metrics: Metrics,
    environ: Mapping[str, str],
    *,
    state_dir: Path,
    cloud_credentials: Any = None,
) -> tuple[ImageGenerator | None, OAuthKeepalive | None]:
    """The `image_create` provider and the OAuth keepalive ([image_gen])."""
    if not cfg.image_gen.enabled:
        return None, None
    from nora.infra.image_gen import (
        OpenAICodexOAuth,
        XaiOAuth,
        build_image_generator,
    )

    image_generator: ImageGenerator | None
    xai_cfg = cfg.image_gen.xai
    codex_cfg = cfg.image_gen.openai_codex
    xai_token = environ.get(xai_cfg.refresh_token_env, "")
    codex_token = environ.get(codex_cfg.refresh_token_env, "")
    xai_lane = (
        XaiOAuth(
            refresh_token=xai_token,
            issuer=xai_cfg.issuer_url,
            state_file=state_dir / "xai-oauth.json",
            timeout_seconds=xai_cfg.timeout_seconds,
        )
        if xai_token
        else None
    )
    # Environment tokens bootstrap only. Rotating credentials live in persistent state.
    codex_lane = (
        OpenAICodexOAuth(
            bootstrap_refresh_token=codex_token,
            issuer=codex_cfg.issuer_url,
            state_file=state_dir / "openai-codex-oauth.json",
        )
        if codex_token
        else None
    )
    if cfg.image_gen.provider == "vertex":
        image_generator, token_env, selected_token = _vertex_image_generator(
            cfg, environ, cloud_credentials=cloud_credentials,
        )
    elif cfg.image_gen.provider == "openai":
        api_cfg = cfg.image_gen.openai
        token_env = api_cfg.api_key_env
        selected_token = environ.get(token_env, "")
        image_generator = build_image_generator(
            provider="openai",
            api_key=selected_token,
            base_url=api_cfg.base_url,
            model=api_cfg.model,
            standard_quality=api_cfg.standard_quality,
            high_quality=api_cfg.high_quality,
            timeout_seconds=api_cfg.timeout_seconds,
            max_reference_images=api_cfg.max_reference_images,
            max_gif_frames=api_cfg.max_gif_frames,
        )
    elif cfg.image_gen.provider == "openai_codex":
        token_env = codex_cfg.refresh_token_env
        image_generator = (
            build_image_generator(
                provider="openai_codex",
                oauth=codex_lane,
                base_url=codex_cfg.base_url,
                model=codex_cfg.model,
                standard_quality=codex_cfg.standard_quality,
                high_quality=codex_cfg.high_quality,
                timeout_seconds=codex_cfg.timeout_seconds,
                max_reference_images=codex_cfg.max_reference_images,
                max_gif_frames=codex_cfg.max_gif_frames,
            )
            if codex_lane is not None
            else None
        )
        selected_token = codex_token
    else:
        token_env = xai_cfg.refresh_token_env
        image_generator = (
            build_image_generator(
                provider=cfg.image_gen.provider,
                oauth=xai_lane,
                base_url=xai_cfg.base_url,
                model=xai_cfg.model,
                quality_model=xai_cfg.quality_model,
                timeout_seconds=xai_cfg.timeout_seconds,
                max_reference_images=xai_cfg.max_reference_images,
            )
            if xai_lane is not None
            else None
        )
        selected_token = xai_token
    if not selected_token:
        log.warning(
            "image_gen enabled but %s is unset — image_create stays unavailable",
            token_env,
        )
    elif image_generator is None:
        # An unknown provider (or unconstructable lane) degrades
        # the tool, never crashes the daemon.
        log.warning(
            "image_gen enabled but provider %r could not be built — "
            "image_create stays unavailable",
            cfg.image_gen.provider,
        )
    keeper = OAuthKeepalive(metrics)
    kept: tuple[tuple[KeptLane | None, bool, float], ...] = (
        (xai_lane, xai_cfg.keepalive, xai_cfg.refresh_interval_hours),
        (codex_lane, codex_cfg.keepalive, codex_cfg.refresh_interval_hours),
    )
    for lane, wanted, hours in kept:
        if lane is not None and wanted:
            keeper.register(lane, KeepaliveTiming(interval_seconds=hours * 3600.0))
    return image_generator, (keeper if keeper.lanes else None)


async def _build_media_custody(
    cfg: Config,
) -> tuple[MediaSourceRegistry | None, BlobStore | None]:
    """Return the media source registry and blob store or two None values without custody."""
    media = cfg.media
    if not media.enabled:
        return None, None
    try:
        cipher = media_cipher(cfg)
    except StartupError as exc:
        if media.rustfs.enabled and media.rustfs.region:
            raise
        log.warning(
            "media custody is OFF: %s. Attachments are recorded without custody until it is.", exc)
        return None, None
    sources = MediaSourceRegistry(
        [
            (
                BridgeMediaSource("signal", bridge_endpoint(cfg, "signal"))
                if cfg.platforms.signal.mode == "bridge"
                else SignalMediaSource(
                    base_url=cfg.platforms.signal.base_url,
                    timeout_seconds=media.timeout_seconds,
                    max_bytes=media.max_bytes,
                )
            ),
            (
                BridgeMediaSource("discord", bridge_endpoint(cfg, "discord"))
                if cfg.platforms.discord.mode == "bridge"
                else DiscordMediaSource(
                    timeout_seconds=media.timeout_seconds, max_bytes=media.max_bytes
                )
            ),
            BridgeMediaSource("whatsapp", bridge_endpoint(cfg, "whatsapp")),
            BridgeMediaSource("instagram", bridge_endpoint(cfg, "instagram")),
        ]
    )
    blobs = await _build_blob_store(cfg, cipher=cipher)
    return sources, blobs


async def _build_blob_store(cfg: Config, *, cipher: BlobCipher) -> BlobStore:
    """The store in use. Only one named by its region raises, rather than use the filesystem."""
    rustfs = cfg.media.rustfs
    fallback = FilesystemBlobStore(cfg.store.data_dir / "media", cipher=cipher)
    if not rustfs.enabled:
        return fallback
    try:
        s3 = files_client(cfg)
    except StartupError as exc:
        if rustfs.region:
            raise
        log.warning("%s — falling back to the filesystem blob store.", exc)
        return fallback
    store = RustfsBlobStore(s3_client=s3, bucket=rustfs.bucket, cipher=cipher)
    try:
        if rustfs.region:
            await asyncio.to_thread(
                check_bucket, s3, bucket=rustfs.bucket, region=rustfs.region)
        else:
            await asyncio.to_thread(store.ensure_bucket)
    except BaseException as exc:
        # A cancellation too must not strand the pool.
        s3.close()
        if rustfs.region or not isinstance(exc, Exception):
            raise
        log.exception(
            "media.rustfs is configured but the bucket could not be reached "
            "or created — falling back to the filesystem blob store."
        )
        return fallback
    return store
