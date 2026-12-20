"""HTTP door for Nora's v1 API: authentication middleware, sign-in steps, routing and envelopes."""

from __future__ import annotations

import inspect
import json
import logging
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from aiohttp import web
from pydantic import ValidationError

from nora.domain.api import Caller, CallerKind, ReadOutcome, ReadRequest

from .contract import build_contract_document
from .envelope import serialize_item_read, serialize_list_read, unavailable_envelope
from .routes import CONTRACT_PATH, CollectionRoute, SignInStep, SignInStepResult

log = logging.getLogger("nora.web.v1")

Identify = Callable[[str | None], Caller | Awaitable[Caller | None] | None]
RecordRead = Callable[[str, str, str], None]
TraceId = Callable[[], str | None]
CloseHook = Callable[[], Awaitable[None]]

_CALLER_KEY = "nora.api.caller"
_NO_STORE = {"Cache-Control": "no-store"}
SIGN_IN_MAX_BODY_BYTES = 4096
_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _http_date(when: datetime) -> str:
    """Format a timezone-aware datetime as an RFC 7231 GMT HTTP-date."""
    utc = when.astimezone(UTC)
    return (
        f"{_DAYS[utc.weekday()]}, {utc.day:02d} {_MONTHS[utc.month - 1]} "
        f"{utc.year:04d} {utc.hour:02d}:{utc.minute:02d}:{utc.second:02d} GMT"
    )


def _unauthorized(*, no_store: bool = False) -> web.Response:
    """Return a minimal 401 response without leaking route details."""
    return web.json_response(
        {"error": "unauthorized"}, status=401, headers=_NO_STORE if no_store else None,
    )


def _unavailable_auth(*, no_store: bool = False) -> web.Response:
    """Return a minimal 503 response when caller identification or sign-in fails."""
    return web.json_response(
        {"error": "unavailable"}, status=503, headers=_NO_STORE if no_store else None,
    )


def _not_found() -> web.Response:
    """Return one identical 404 shape for unknown and disallowed paths."""
    return web.json_response({"error": "not_found"}, status=404)


def _validate_portal_origin(origin: str) -> str:
    """Validate an exact HTTP(S) origin with no wildcard, userinfo, path, query or fragment."""
    if not isinstance(origin, str) or not origin or any(ch.isspace() for ch in origin):
        raise ValueError("portal_origin must be a non-empty http(s) origin")
    if "*" in origin:
        raise ValueError("portal_origin must not contain wildcards")
    parsed = urlsplit(origin)
    try:
        _ = parsed.port
    except ValueError as exc:
        raise ValueError("portal_origin has an invalid port") from exc
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("portal_origin must use http or https with a host")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("portal_origin must not contain credentials")
    if parsed.path or parsed.query or parsed.fragment:
        raise ValueError("portal_origin must not contain a path, query or fragment")
    if origin != f"{parsed.scheme}://{parsed.netloc}":
        raise ValueError("portal_origin must be a normalized origin")
    return origin


def _validate_unique(
    routes: Sequence[CollectionRoute[Any]],
    sign_in_steps: Sequence[SignInStep[Any, Any]] = (),
) -> None:
    """Refuse duplicate stable names, duplicate steps or duplicate paths when building a door."""
    seen_names: set[str] = set()
    seen_paths: set[str] = {CONTRACT_PATH}
    for route in routes:
        if route.stable_name in seen_names:
            raise ValueError(f"duplicate route stable name: {route.stable_name!r}")
        seen_names.add(route.stable_name)
        if route.list_path in seen_paths:
            raise ValueError(f"duplicate route path: {route.list_path!r}")
        seen_paths.add(route.list_path)
        if route.item_path is not None:
            if route.item_path in seen_paths:
                raise ValueError(f"duplicate route path: {route.item_path!r}")
            seen_paths.add(route.item_path)
    seen_steps: set[str] = set()
    for step in sign_in_steps:
        if not isinstance(step, SignInStep):
            raise TypeError("sign_in_steps entries must be SignInStep instances")
        if step.step.value in seen_steps:
            raise ValueError(f"duplicate sign-in step: {step.step.value!r}")
        seen_steps.add(step.step.value)
        if step.path in seen_paths:
            raise ValueError(f"duplicate route path: {step.path!r}")
        seen_paths.add(step.path)


def _callers_for_path(
    path: str,
    routes: Sequence[CollectionRoute[Any]],
) -> frozenset[CallerKind] | None:
    """Return the allowed caller kinds for a concrete request path, or None if unmatched."""
    for route in routes:
        if path == route.list_path:
            return route.callers
        if route.item_path is not None and path.startswith(route.list_path + "/"):
            rest = path[len(route.list_path) + 1 :]
            if rest and "/" not in rest:
                return route.callers
    return None


def _extract_cookie(request: web.Request, name: str) -> tuple[bool, str | None]:
    """Return `(present, value)` for `name`; duplicate entries report `(True, None)`."""
    matches: list[str] = []
    for header in request.headers.getall("Cookie", []):
        for pair in header.split(";"):
            part = pair.strip()
            if not part or "=" not in part:
                continue
            key, val = part.split("=", 1)
            if key.strip() == name:
                val = val.strip()
                if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
                    val = val[1:-1]
                matches.append(val)
    if not matches:
        return False, None
    if len(matches) > 1:
        return True, None
    return True, matches[0]


async def _read_bounded_body(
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


def _make_list_view(
    route: CollectionRoute[Any],
    *,
    record: RecordRead,
    trace_id: TraceId,
) -> Callable[[web.Request], Awaitable[web.Response]]:
    """Build the aiohttp handler for a declared collection list route."""

    async def _handle(request: web.Request) -> web.Response:
        caller: Caller = request[_CALLER_KEY]
        if caller.kind not in route.callers:
            return _not_found()
        read_request = ReadRequest(caller=caller)
        try:
            read = await route.list_handler(read_request)
            status, body = serialize_list_read(
                read, item_type=route.item_type, trace_id=trace_id(),
            )
            outcome = read.outcome
        except Exception as exc:  # noqa: BLE001 — fail closed as unavailable, never empty ok
            log.error(
                "api read failed: contract=%s collection=%s error=%s",
                route.contract.value,
                route.collection,
                type(exc).__name__,
            )
            outcome = ReadOutcome.UNAVAILABLE
            status = 503
            body = unavailable_envelope(
                source=route.stable_name,
                when=datetime.now(UTC),
                trace_id=trace_id(),
            )
        record(route.contract.value, route.collection, outcome.value)
        return web.json_response(body, status=status)

    return _handle


def _make_item_view(
    route: CollectionRoute[Any],
    *,
    record: RecordRead,
    trace_id: TraceId,
) -> Callable[[web.Request], Awaitable[web.Response]]:
    """Build the aiohttp handler for a declared one-item route."""
    item_handler = route.item_handler
    if item_handler is None:
        raise ValueError(f"route {route.stable_name!r} has no item_handler")

    async def _handle(request: web.Request) -> web.Response:
        caller: Caller = request[_CALLER_KEY]
        if caller.kind not in route.callers:
            return _not_found()
        item_id = request.match_info["id"]
        if not item_id.strip():
            return _not_found()
        read_request = ReadRequest(caller=caller, item_id=item_id)
        try:
            read = await item_handler(read_request)
            status, body = serialize_item_read(
                read, item_type=route.item_type, trace_id=trace_id(),
            )
            outcome = read.outcome
        except Exception as exc:  # noqa: BLE001 — fail closed as unavailable, never empty ok
            log.error(
                "api item read failed: contract=%s collection=%s error=%s",
                route.contract.value,
                route.collection,
                type(exc).__name__,
            )
            outcome = ReadOutcome.UNAVAILABLE
            status = 503
            body = unavailable_envelope(
                source=route.stable_name,
                when=datetime.now(UTC),
                trace_id=trace_id(),
            )
        record(route.contract.value, route.collection, outcome.value)
        return web.json_response(body, status=status)

    return _handle


def _make_sign_in_view(
    step: SignInStep[Any, Any],
    *,
    portal_origin: str,
    session_cookie: str,
) -> Callable[[web.Request], Awaitable[web.Response]]:
    """Build the aiohttp handler for one declared unauthenticated sign-in step."""

    async def _handle(request: web.Request) -> web.Response:
        origins = request.headers.getall("Origin", [])
        if len(origins) != 1 or origins[0] != portal_origin:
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
            result = await step.handler(req_model)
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
        if result.status == 503:
            return _unavailable_auth(no_store=True)
        if result.status != step.success_status or result.payload is None:
            return _unavailable_auth(no_store=True)
        if result.session_token is not None and not step.sets_session_cookie:
            return _unavailable_auth(no_store=True)

        body = step.response_type.model_validate(result.payload).model_dump(mode="json")
        response = web.json_response(body, status=result.status, headers=_NO_STORE)
        if result.session_token is not None and result.session_expires_at is not None:
            expires_utc = result.session_expires_at.astimezone(UTC)
            max_age = max(0, int((expires_utc - datetime.now(UTC)).total_seconds()))
            response.set_cookie(
                session_cookie,
                result.session_token,
                path="/",
                expires=_http_date(expires_utc),
                max_age=str(max_age),
                httponly=True,
                secure=True,
                samesite="Lax",
            )
        return response

    return _handle


def build_door(
    *,
    routes: Sequence[CollectionRoute[Any]],
    identify: Identify,
    record: RecordRead,
    trace_id: TraceId,
    sign_in_steps: Sequence[SignInStep[Any, Any]] = (),
    portal_origin: str | None = None,
    session_cookie: str | None = None,
    identify_cookie: Identify | None = None,
    on_close: Sequence[CloseHook] = (),
) -> web.Application:
    """Build an authenticated aiohttp application serving declared v1 routes and /v1/contract."""
    declared_routes = tuple(routes)
    declared_steps = tuple(sign_in_steps)
    _validate_unique(declared_routes, declared_steps)
    if (session_cookie is None) != (identify_cookie is None):
        raise ValueError("session_cookie and identify_cookie must be set together")
    validated_origin: str | None = None
    if portal_origin is not None:
        validated_origin = _validate_portal_origin(portal_origin)
    if declared_steps:
        if validated_origin is None:
            raise ValueError("sign-in steps require a configured portal_origin")
        if session_cookie is None:
            raise ValueError("sign-in steps require a session_cookie")

    sign_in_paths = frozenset(step.path for step in declared_steps)
    contract_doc = build_contract_document(declared_routes, sign_in_steps=declared_steps)

    @web.middleware
    async def _authenticate(
        request: web.Request,
        handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
    ) -> web.StreamResponse:
        if request.method == "POST" and request.path in sign_in_paths:
            return await handler(request)
        auth_headers = request.headers.getall("Authorization", [])
        if len(auth_headers) > 1:
            return _unauthorized()
        authorization = auth_headers[0] if auth_headers else None
        if session_cookie is not None and identify_cookie is not None:
            has_cookie, cookie_value = _extract_cookie(request, session_cookie)
            if has_cookie and auth_headers:
                return _unauthorized()
            if has_cookie:
                if cookie_value is None:
                    return _unauthorized()
                authenticator = identify_cookie
                presented: str | None = cookie_value
            else:
                authenticator = identify
                presented = authorization
        else:
            authenticator = identify
            presented = authorization
        try:
            candidate = authenticator(presented)
            caller = await candidate if inspect.isawaitable(candidate) else candidate
        except Exception as exc:  # noqa: BLE001 — an unreadable auth check fails closed as 503
            log.error("api caller identification failed: %s", type(exc).__name__)
            return _unavailable_auth()
        if caller is None:
            return _unauthorized()
        if not isinstance(caller, Caller):
            log.error("api caller identification returned non-Caller: %s", type(caller).__name__)
            return _unavailable_auth()
        request[_CALLER_KEY] = caller
        try:
            return await handler(request)
        except web.HTTPNotFound:
            return _not_found()
        except web.HTTPMethodNotAllowed:
            allowed = _callers_for_path(request.path, declared_routes)
            if allowed is not None and caller.kind not in allowed:
                return _not_found()
            raise

    app = web.Application(middlewares=[_authenticate])

    async def _contract(_request: web.Request) -> web.Response:
        return web.json_response(contract_doc)

    app.router.add_get(CONTRACT_PATH, _contract)
    for route in declared_routes:
        app.router.add_get(
            route.list_path,
            _make_list_view(route, record=record, trace_id=trace_id),
        )
        if route.item_path is not None:
            app.router.add_get(
                route.item_path,
                _make_item_view(route, record=record, trace_id=trace_id),
            )
    if declared_steps:
        if validated_origin is None or session_cookie is None:
            raise ValueError("sign-in steps require portal_origin and session_cookie")
        for step in declared_steps:
            app.router.add_post(
                step.path,
                _make_sign_in_view(
                    step,
                    portal_origin=validated_origin,
                    session_cookie=session_cookie,
                ),
            )

    if on_close:
        close_hooks = tuple(on_close)

        async def _shutdown(_app: web.Application) -> None:
            for hook in close_hooks:
                await hook()

        app.on_shutdown.append(_shutdown)

    return app
