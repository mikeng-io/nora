"""The view of one declared sign-in step on the v1 door."""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from aiohttp import web
from pydantic import ValidationError

from .body import CALLER_KEY, COOKIE_AUTH_KEY
from .body import read_bounded_body as _read_bounded_body
from .responses import NO_STORE as _NO_STORE
from .responses import unauthorized as _unauthorized
from .responses import unavailable_auth as _unavailable_auth
from .routes import SignInStep, SignInStepResult

log = logging.getLogger("nora.web.v1")

ReplacedSession = Callable[[str], Awaitable[None]]


def make_sign_in_view(
    step: SignInStep[Any, Any],
    *,
    portal_origin: str,
    session_cookie: str,
    replaced: ReplacedSession | None = None,
) -> Callable[[web.Request], Awaitable[web.Response]]:
    """Build the aiohttp handler for one declared sign-in step. `replaced` is told the token that
    the browser held until the step opened another session for it."""
    act: Callable[..., Awaitable[Any]] = step.handler

    async def _handle(request: web.Request) -> web.Response:
        if step.needs_session and request.get(COOKIE_AUTH_KEY) is not True:
            return _unauthorized(no_store=True)
        origins = request.headers.getall("Origin", [])
        if origins != ([] if step.from_server else [portal_origin]):
            return web.json_response({"error": "forbidden"}, status=403, headers=_NO_STORE)

        raw = await _read_bounded_body(request)
        if raw is None:
            return web.json_response(
                {"error": "payload_too_large"}, status=413, headers=_NO_STORE,
            )

        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return web.json_response({"error": "bad_request"}, status=400, headers=_NO_STORE)
        if not isinstance(parsed, dict):
            return web.json_response({"error": "bad_request"}, status=400, headers=_NO_STORE)
        try:
            req_model = step.request_type.model_validate(parsed)
        except ValidationError:
            return web.json_response({"error": "bad_request"}, status=400, headers=_NO_STORE)

        try:
            result = await (act(req_model, request[CALLER_KEY]) if step.needs_session
                            else act(req_model))
        except Exception as exc:  # noqa: BLE001 — fail closed without logging inputs
            log.error(
                "sign-in step failed: step=%s error=%s",
                step.step.value,
                type(exc).__name__,
            )
            return _unavailable_auth(no_store=True)

        if not isinstance(result, SignInStepResult):
            log.error("sign-in step returned unexpected type: %s", type(result).__name__)
            return _unavailable_auth(no_store=True)
        if result.status == 401:
            return _unauthorized(no_store=True)
        if result.status == 403:
            refused = {"error": "refused"} if result.needs is None else result.needs.refusal()
            return web.json_response(refused, status=403, headers=_NO_STORE)
        if result.status == 409 and step.one_first:
            return web.json_response({"error": "another_was_first"}, status=409, headers=_NO_STORE)
        if result.status == 503:
            return _unavailable_auth(no_store=True)
        if result.status != step.success_status or result.payload is None:
            return _unavailable_auth(no_store=True)
        if result.session_token is not None and not step.sets_session_cookie:
            return _unavailable_auth(no_store=True)

        body = step.response_type.model_validate(result.payload).model_dump(mode="json")
        response = web.json_response(body, status=result.status, headers=_NO_STORE)
        if result.session_token is not None and result.session_expires_at is not None:
            left = result.session_expires_at - datetime.now(UTC)
            max_age = max(0, int(left.total_seconds()))
            response.set_cookie(
                session_cookie,
                result.session_token,
                path="/",
                max_age=str(max_age),
                httponly=True,
                secure=True,
                samesite="Lax",
            )
            held = request.cookies.get(session_cookie)
            if replaced is not None and held and held != result.session_token:
                await replaced(held)
        return response

    return _handle
