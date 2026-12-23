"""Fixed error responses of the v1 door: none of them echoes anything from the request."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from nora.domain.api import FreshProofStep, ProofWay

#: What a refusal for want of fresh proof says beside its `error`.
FRESH_PROOF_PROPERTIES: dict[str, Any] = {
    "step": {"type": "string", "enum": [step.value for step in FreshProofStep]},
    "steps": {
        "type": "array",
        "items": {"type": "string", "enum": [way.value for way in ProofWay]},
        "description": "With `fresh_proof_required`: every `kind` of `POST /v1/sign-in/proof` "
        "that would do for this person. Nothing was recorded, so the same request, its id "
        "included, is sent again after it.",
    },
    "reason": {
        "type": "string", "enum": ["set_up_at_host"],
        "description": "With `fresh_proof_required` and no `steps`: this person must show a "
        "passkey or a second factor and has none that works, because they hold a management "
        "action, or because it belongs to a former identity. A code never stands in for one, so "
        "whoever runs Nora has to set one up with them at the host first.",
    },
}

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
