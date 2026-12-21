"""Fixed error responses of the v1 door: none of them echoes anything from the request."""

from __future__ import annotations

from aiohttp import web

NO_STORE = {"Cache-Control": "no-store"}


def unauthorized(*, no_store: bool = False) -> web.Response:
    """Return a minimal 401 response without leaking route details."""
    return web.json_response(
        {"error": "unauthorized"}, status=401, headers=NO_STORE if no_store else None,
    )


def unavailable_auth(*, no_store: bool = False) -> web.Response:
    """Return a minimal 503 response when caller identification or sign-in fails."""
    return web.json_response(
        {"error": "unavailable"}, status=503, headers=NO_STORE if no_store else None,
    )


def not_found() -> web.Response:
    """Return one identical 404 shape for unknown and disallowed paths."""
    return web.json_response({"error": "not_found"}, status=404)


def bad_request() -> web.Response:
    """Return a minimal 400 response without echoing request values."""
    return web.json_response({"error": "bad_request"}, status=400)
