"""Shared request helpers and context keys for Nora's v1 API door."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from nora.domain.api import Caller

CALLER_KEY = "nora.api.caller"
COOKIE_AUTH_KEY = "nora.api.cookie_auth"
# A closure that asks the door's caller check again; the token it holds is never on the request.
REIDENTIFY_KEY = "nora.api.reidentify"
SIGN_IN_MAX_BODY_BYTES = 4096
PERSON_HEADER = "Nora-Person"
PERSON_PARAMETER: dict[str, Any] = {
    "name": PERSON_HEADER,
    "in": "header",
    "required": False,
    "description": (
        "The person the client acts for. The operation is refused when somebody else is "
        "signed in. It never sets the actor."
    ),
    "schema": {"type": "string"},
}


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


def refused_sender(
    request: web.Request, caller: Caller, portal_origin: str | None,
) -> web.Response | None:
    """The refusal of an operation or an upload a browser sent from elsewhere than the portal's
    own origin, or that was made for somebody else than who is signed in; None lets it in."""
    if request.get(COOKIE_AUTH_KEY, False):
        origins = request.headers.getall("Origin", [])
        if portal_origin is None or len(origins) != 1 or origins[0] != portal_origin:
            return web.json_response({"error": "forbidden"}, status=403)
    if any(named != caller.person_id for named in request.headers.getall(PERSON_HEADER, [])):
        return web.json_response({"error": "different_person"}, status=403)
    return None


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
