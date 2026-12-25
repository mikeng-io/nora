"""The signed URL authorizes a direct fetch. Check the event-supplied host before connecting because
a forged payload can point anywhere. Allow dotted domain suffixes because CDN edge hosts vary by
location. Contain failures so an attachment cannot cost the message."""

from __future__ import annotations

import logging
from urllib.parse import urlsplit

import aiohttp

from nora.domain.media import MediaBytes, MediaRef
from nora.domain.stream_read import read_limited
from nora.platform.bridge.media import RefusedAddressError, get_bounded

log = logging.getLogger("nora.platform.instagram.media")

# Matches `DiscordMediaSource`'s reasoning: this runs on the ingest path the
# listener awaits, so a wedged CDN costs seconds and an honest miss, never the
# message.
DEFAULT_TIMEOUT_SECONDS = 8.0
# The class default is a floor for tests and direct construction;
# `nora.app.composition` wires the real deployment to `media.max_bytes`, the
# same 100 MiB ceiling Signal and Discord get.
DEFAULT_MAX_BYTES = 2 * 1024 * 1024
# Match dotted CDN suffixes and require exact matches for bare hosts.
DEFAULT_ATTACHMENT_HOST_SUFFIXES = frozenset({".fbcdn.net", ".cdninstagram.com"})

_ATTACHMENT_PREFIX = "attachment:"


def _host_allowed(host: str | None, suffixes: frozenset[str] | set[str]) -> bool:
    """Match exact hosts or dotted suffixes so lookalike domains cannot pass a substring check."""
    if not host:
        return False
    host = host.lower()
    return any(
        host.endswith(suffix) if suffix.startswith(".") else host == suffix
        for suffix in suffixes
    )


class InstagramMediaSource:
    """Satisfies `nora.domain.ports.MediaSource` for Instagram."""

    platform = "instagram"

    def __init__(
        self,
        *,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        max_bytes: int = DEFAULT_MAX_BYTES,
        attachment_host_suffixes: frozenset[str] | set[str] = (
            DEFAULT_ATTACHMENT_HOST_SUFFIXES
        ),
    ) -> None:
        self._timeout = timeout_seconds
        self._max_bytes = max_bytes
        self._host_suffixes = attachment_host_suffixes

    async def fetch(self, *, ref: MediaRef) -> MediaBytes:
        """Report unavailable downloads with bounded reasons because they become metric labels; the
        same five reasons Discord reports, so one dashboard reads both."""
        if not ref.fetch_token.startswith(_ATTACHMENT_PREFIX):
            # One-time media deliberately lacks an attachment token. Never attempt to fetch it:
            # fetching view-once media is viewing it, visible to the sender, an operator's decision.
            return MediaBytes(available=False, reason="not_supported")

        url = ref.fetch_token[len(_ATTACHMENT_PREFIX):]
        if not _host_allowed(urlsplit(url).hostname, self._host_suffixes):
            log.warning("attachment token off Instagram's own CDN hosts")
            return MediaBytes(available=False, reason="bad_token")
        return await self._get(url)

    async def _get(self, url: str) -> MediaBytes:
        try:
            status, declared, data = await get_bounded(
                url, allowed=lambda host: _host_allowed(host, self._host_suffixes),
                timeout_seconds=self._timeout, max_bytes=self._max_bytes,
            )
            if status == 404:
                return MediaBytes(available=False, reason="not_found")
            if status != 200:
                log.warning("instagram CDN: HTTP %s", status)
                return MediaBytes(available=False, reason="unreachable")
            if declared is not None and declared > self._max_bytes:
                return MediaBytes(available=False, reason="too_large")
        except RefusedAddressError:
            log.warning("instagram CDN led to an address it may not be read from")
            return MediaBytes(available=False, reason="bad_token")
        except Exception as exc:                                   # noqa: BLE001
            # Blind and narrowly scoped: every transport failure is the same
            # answer to this caller, and the port forbids raising.
            log.warning("instagram CDN unreachable: %s", type(exc).__name__)
            return MediaBytes(available=False, reason="unreachable")

        if len(data) > self._max_bytes:
            # The declared length can be absent or wrong, so the real length is
            # checked too.
            return MediaBytes(available=False, reason="too_large")
        return MediaBytes(available=True, data=data)


async def _read_limited(stream: aiohttp.StreamReader, limit: int) -> bytes:
    """Loop to the byte ceiling because the first read may contain only one chunk."""
    return await read_limited(stream, limit)
