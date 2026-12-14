"""Require constant-time bearer verification because sign-in cannot trust the network. Bind codes to
purpose, defaulting to sign_in. Return 202 with an ID regardless of delivery and the same 401 for
wrong, expired or unknown codes to prevent disclosure. Malformed bodies get 400. Share the health
app to avoid another port."""

from __future__ import annotations

import hmac
import json
import logging
from dataclasses import asdict
from typing import Any

from aiohttp import web

from nora.domain.otp import OtpUnavailableError
from nora.domain.otp_account import CODE_ISSUER

log = logging.getLogger("nora.web.otp")

_REFUSED = {"error": "refused"}


def register_otp_routes(app: web.Application, *, otp: Any, api_token: str) -> None:
    """`otp` is a `nora.app.otp.OtpService` (duck-typed: `nora.web` does not
    import the application layer). `api_token` must be non-empty; composition
    refuses to start without it."""
    if not api_token:
        raise ValueError("register_otp_routes needs a non-empty api_token")
    expected = f"Bearer {api_token}".encode()

    def _authorized(request: web.Request) -> bool:
        given = request.headers.get("Authorization", "").encode()
        return hmac.compare_digest(given, expected)

    async def _body(request: web.Request) -> dict[str, Any] | None:
        try:
            body = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
            return None
        return body if isinstance(body, dict) else None

    async def request_code(request: web.Request) -> web.Response:
        if not _authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        body = await _body(request) or {}
        identifier = body.get("identifier")
        platform = body.get("platform")
        purpose = body.get("purpose", "sign_in")
        if not all(isinstance(f, str) and f for f in (identifier, platform, purpose)):
            return web.json_response({"error": "bad_request"}, status=400)
        try:
            challenge_id = await otp.request(
                identifier=identifier, platform=platform, purpose=purpose,
            )
        except ValueError:
            return web.json_response({"error": "bad_request"}, status=400)
        return web.json_response({"challengeId": challenge_id}, status=202)

    async def verify_code(request: web.Request) -> web.Response:
        if not _authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        body = await _body(request) or {}
        challenge_id, code = body.get("challengeId"), body.get("code")
        purpose = body.get("purpose", "sign_in")
        if not all(isinstance(f, str) for f in (challenge_id, code, purpose)):
            return web.json_response({"error": "bad_request"}, status=400)
        if getattr(otp, "managed", False):
            try:
                verified = await otp.verify_account(challenge_id=challenge_id,
                                                     code=code, purpose=purpose)
            except OtpUnavailableError:
                return web.json_response({"error": "unavailable"}, status=503,
                                         headers={"Cache-Control": "no-store"})
            if verified is None:
                return web.json_response(_REFUSED, status=401)
            return web.json_response({"personId": verified.person_id, "managedIdentity": {
                "authentication": {"sessionId": "otp:" + verified.challenge_id,
                    "account": asdict(verified.account),
                    "method": verified.account.platform + "_code", "proofIssuer": CODE_ISSUER,
                    "authenticatedAt": int(verified.verified_at.timestamp())},
                "binding": asdict(verified.binding)}}, headers={"Cache-Control": "no-store"})
        person_id = await otp.verify(challenge_id=challenge_id, code=code, purpose=purpose)
        if person_id is None:
            return web.json_response(_REFUSED, status=401)
        return web.json_response({"personId": person_id})

    app.router.add_post("/app/v1/otp/request", request_code)
    app.router.add_post("/app/v1/otp/verify", verify_code)
