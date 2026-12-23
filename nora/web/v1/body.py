"""Shared request helpers and context keys for Nora's v1 API door."""

from __future__ import annotations

from aiohttp import web

CALLER_KEY = "nora.api.caller"
COOKIE_AUTH_KEY = "nora.api.cookie_auth"
# A closure that asks the door's caller check again; the token it holds is never on the request.
REIDENTIFY_KEY = "nora.api.reidentify"
SIGN_IN_MAX_BODY_BYTES = 4096


def proves_same_origin(request: web.Request, portal_origin: str | None) -> bool:
    """`Sec-Fetch-Site: same-origin` or an `Origin` equal to `portal_origin`. A header that is
    repeated or contradicts the other, neither header, or no portal origin is no proof."""
    if portal_origin is None:
        return False
    origins = request.headers.getall("Origin", [])
    sites = request.headers.getall("Sec-Fetch-Site", [])
    if len(origins) > 1 or len(sites) > 1 or not (origins or sites):
        return False
    return all(o == portal_origin for o in origins) and all(s == "same-origin" for s in sites)


async def read_bounded_body(
    request: web.Request, *, limit: int = SIGN_IN_MAX_BODY_BYTES,
) -> bytes | None:
    """Read at most `limit` bytes; refuse a larger body before reading it whole. One that is not
    what its headers say, such as a corrupt gzip, is a bad request."""
    content_length = request.content_length
    if content_length is not None and content_length > limit:
        return None
    chunks: list[bytes] = []
    total = 0
    try:
        async for chunk in request.content.iter_chunked(min(limit + 1, 4096)):
            total += len(chunk)
            if total > limit:
                return None
            chunks.append(chunk)
    except web.RequestPayloadError:
        raise web.HTTPBadRequest(
            text='{"error": "bad_request"}', content_type="application/json") from None
    return b"".join(chunks)
