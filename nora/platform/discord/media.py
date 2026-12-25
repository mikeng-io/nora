"""Derive sticker URLs from IDs but retain attachment URLs because IDs cannot reconstruct them.
Allowlist attachment hosts before connecting because the event supplies the URL. Contain failures so
media retrieval cannot cost a message."""

from __future__ import annotations

import logging
from urllib.parse import urlsplit

import aiohttp

from nora.domain.media import MediaBytes, MediaRef
from nora.domain.stream_read import read_limited
from nora.platform.bridge.media import RefusedAddressError, get_bounded

log = logging.getLogger("nora.platform.discord.media")

DEFAULT_CDN_BASE = "https://media.discordapp.net"
# Matches `SignalMediaSource`'s reasoning: this runs on the ingest path the
# listener awaits, so a wedged CDN costs seconds and an honest miss, never the
# message.
DEFAULT_TIMEOUT_SECONDS = 8.0
# Class default leaves room for stickers (Discord caps them at 512 KiB); composition wires the
# deployment to `media.max_bytes`, since an attachment is not bounded the way a sticker is.
DEFAULT_MAX_BYTES = 2 * 1024 * 1024
# Reject hosts outside Discord's attachment list before opening a socket.
DEFAULT_ATTACHMENT_HOSTS = frozenset({"cdn.discordapp.com", "media.discordapp.net"})

_ATTACHMENT_PREFIX = "attachment:"

# The file extension each sticker container is actually served under.
_EXTENSION = {"png": "png", "apng": "png", "gif": "gif", "lottie": "json"}


class DiscordMediaSource:
    """Satisfies `nora.domain.ports.MediaSource` for Discord."""

    platform = "discord"

    def __init__(
        self,
        *,
        cdn_base: str = DEFAULT_CDN_BASE,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        max_bytes: int = DEFAULT_MAX_BYTES,
        attachment_hosts: frozenset[str] | set[str] = DEFAULT_ATTACHMENT_HOSTS,
    ) -> None:
        self._cdn_base = cdn_base.rstrip("/")
        self._timeout = timeout_seconds
        self._max_bytes = max_bytes
        self._attachment_hosts = attachment_hosts

    async def fetch(self, *, ref: MediaRef) -> MediaBytes:
        """Sticker or attachment bytes, or why not, in a closed set of reasons (a metric label):
        `not_supported`, `bad_token` (also an address off Discord's own hosts), `unreachable`,
        `not_found`, `too_large`."""
        if ref.sticker:
            parts = ref.fetch_token.split(":")
            if len(parts) != 3 or parts[0] != "sticker" or not parts[1].isdigit():
                log.warning("sticker token this adapter cannot read")
                return MediaBytes(available=False, reason="bad_token")
            extension = _EXTENSION.get(parts[2])
            if extension is None:
                return MediaBytes(available=False, reason="bad_token")
            return await self._get(f"{self._cdn_base}/stickers/{parts[1]}.{extension}")

        if ref.fetch_token.startswith(_ATTACHMENT_PREFIX):
            url = ref.fetch_token[len(_ATTACHMENT_PREFIX):]
            if urlsplit(url).hostname not in self._attachment_hosts:
                log.warning("attachment token off Discord's own CDN host")
                return MediaBytes(available=False, reason="bad_token")
            return await self._get(url)

        # Not a sticker and no attachment URL was recorded — an embed, or some
        # future Discord object `_media_ref`/`_sticker_ref` do not cover.
        return MediaBytes(available=False, reason="not_supported")

    def _own_host(self, host: str | None) -> bool:
        return host in self._attachment_hosts or host == urlsplit(self._cdn_base).hostname

    async def _get(self, url: str) -> MediaBytes:
        try:
            status, declared, data = await get_bounded(
                url, allowed=self._own_host, timeout_seconds=self._timeout,
                max_bytes=self._max_bytes,
            )
            if status == 404:
                return MediaBytes(available=False, reason="not_found")
            if status != 200:
                log.warning("discord CDN: HTTP %s", status)
                return MediaBytes(available=False, reason="unreachable")
            if declared is not None and declared > self._max_bytes:
                return MediaBytes(available=False, reason="too_large")
        except RefusedAddressError:
            log.warning("discord CDN led to an address it may not be read from")
            return MediaBytes(available=False, reason="bad_token")
        except Exception as exc:                                   # noqa: BLE001
            # Blind and narrowly scoped: every transport failure is the same
            # answer to this caller, and the port forbids raising.
            log.warning("discord CDN unreachable: %s", type(exc).__name__)
            return MediaBytes(available=False, reason="unreachable")

        if len(data) > self._max_bytes:
            # The declared length can be absent or wrong, so the real length is
            # checked too — the same belt-and-braces `SignalMediaSource._decode`
            # applies to its base64.
            return MediaBytes(available=False, reason="too_large")
        return MediaBytes(available=True, data=data)


async def _read_limited(stream: aiohttp.StreamReader, limit: int) -> bytes:
    """Loop to the byte limit because one read can return only the first buffered chunk."""
    return await read_limited(stream, limit)
