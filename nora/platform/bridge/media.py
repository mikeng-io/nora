"""Shared bounded HTTP reads for platform media adapters."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

import aiohttp
from yarl import URL

from ...domain.media import MediaBytes
from ...domain.stream_read import read_limited

#: A CDN hands a file on once or twice; more is a loop.
MAX_REDIRECTS = 3
_REDIRECTS = frozenset({301, 302, 303, 307, 308})


class RefusedAddressError(Exception):
    """An address, or one it redirects to, is not one the caller may read."""


async def get_bounded(
    url: str, *, allowed: Callable[[str | None], bool], timeout_seconds: float, max_bytes: int,
) -> tuple[int, int | None, bytes]:
    """GET without caller headers and read through EOF or one byte over limit. `allowed` judges the
    host of `url` and of every redirect before a socket opens; none may leave HTTPS."""
    async with (
        asyncio.timeout(timeout_seconds),
        aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None)) as session,
    ):
        address = URL(url)
        schemes = {"https", address.scheme}
        for _ in range(MAX_REDIRECTS + 1):
            # The zone of an IPv6 address may spell an allowed name: `[::1%.a-cdn.net]`.
            if address.scheme not in schemes or "%" in (address.host or "") \
                    or not allowed(address.host):
                raise RefusedAddressError
            async with session.get(address, allow_redirects=False) as response:
                location = response.headers.get("Location")
                if response.status in _REDIRECTS and location:
                    schemes = {"https", address.scheme}
                    address = address.join(URL(location))
                    continue
                if response.status != 200:
                    return response.status, response.content_length, b""
                declared = response.content_length
                if declared is not None and declared > max_bytes:
                    return response.status, declared, b""
                data = await read_limited(response.content, max_bytes)
                return response.status, declared, data
    raise RefusedAddressError


async def fetch_bounded_media(
    url: str,
    *,
    allowed: Callable[[str | None], bool],
    timeout_seconds: float,
    max_bytes: int,
    label: str,
    logger: logging.Logger,
) -> MediaBytes:
    """Fetch a host-checked CDN URL and map status, size, and transport failures to MediaBytes."""
    try:
        status, declared, data = await get_bounded(
            url, allowed=allowed, timeout_seconds=timeout_seconds, max_bytes=max_bytes,
        )
        if status == 404:
            return MediaBytes(available=False, reason="not_found")
        if status != 200:
            logger.warning("%s: HTTP %s", label, status)
            return MediaBytes(available=False, reason="unreachable")
        if declared is not None and declared > max_bytes:
            return MediaBytes(available=False, reason="too_large")
    except RefusedAddressError:
        logger.warning("%s led to an address it may not be read from", label)
        return MediaBytes(available=False, reason="bad_token")
    except Exception as exc:  # noqa: BLE001
        # Blind and narrowly scoped: every transport failure is the same
        # answer to this caller, and the port forbids raising.
        logger.warning("%s unreachable: %s", label, type(exc).__name__)
        return MediaBytes(available=False, reason="unreachable")

    if len(data) > max_bytes:
        # The declared length can be absent or wrong, so the real length is checked too.
        return MediaBytes(available=False, reason="too_large")
    return MediaBytes(available=True, data=data)
