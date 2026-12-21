"""Shared request helpers and context keys for Nora's v1 API door."""

from __future__ import annotations

from aiohttp import web

CALLER_KEY = "nora.api.caller"
COOKIE_AUTH_KEY = "nora.api.cookie_auth"
# A closure that asks the door's caller check again; the token it holds is never on the request.
REIDENTIFY_KEY = "nora.api.reidentify"
SIGN_IN_MAX_BODY_BYTES = 4096


async def read_bounded_body(
    request: web.Request, *, limit: int = SIGN_IN_MAX_BODY_BYTES,
) -> bytes | None:
    """Read at most `limit` bytes; refuse a larger body before reading it whole."""
    content_length = request.content_length
    if content_length is not None and content_length > limit:
        return None
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.content.iter_chunked(min(limit + 1, 4096)):
        total += len(chunk)
        if total > limit:
            return None
        chunks.append(chunk)
    return b"".join(chunks)
