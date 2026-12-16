"""Shared bounded HTTP reads for platform media adapters."""

from __future__ import annotations

import aiohttp

from ...domain.stream_read import read_limited


async def get_bounded(
    url: str, *, timeout_seconds: float, max_bytes: int,
) -> tuple[int, int | None, bytes]:
    """GET without caller headers and read through EOF or one byte over limit."""
    timeout = aiohttp.ClientTimeout(total=timeout_seconds)
    async with (
        aiohttp.ClientSession(timeout=timeout) as session,
        session.get(url) as response,
    ):
        if response.status != 200:
            return response.status, response.content_length, b""
        declared = response.content_length
        if declared is not None and declared > max_bytes:
            return response.status, declared, b""
        data = await read_limited(response.content, max_bytes)
        return response.status, declared, data
