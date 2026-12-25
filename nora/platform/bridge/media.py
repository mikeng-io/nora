"""Shared bounded HTTP reads for platform media adapters."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import aiohttp
from yarl import URL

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
