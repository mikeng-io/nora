"""HTTP door for Nora's v1 API: authentication middleware, routing and envelope serving."""

from __future__ import annotations

import inspect
import logging
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from aiohttp import web

from nora.domain.api import Caller, CallerKind, ReadOutcome, ReadRequest

from .contract import build_contract_document
from .envelope import serialize_item_read, serialize_list_read, unavailable_envelope
from .routes import CONTRACT_PATH, CollectionRoute

log = logging.getLogger("nora.web.v1")

Identify = Callable[[str | None], Caller | Awaitable[Caller | None] | None]
RecordRead = Callable[[str, str, str], None]
TraceId = Callable[[], str | None]

_CALLER_KEY = "nora.api.caller"


def _unauthorized() -> web.Response:
    """Return a minimal 401 response without leaking route details."""
    return web.json_response({"error": "unauthorized"}, status=401)


def _unavailable_auth() -> web.Response:
    """Return a minimal 503 response when caller identification fails."""
    return web.json_response({"error": "unavailable"}, status=503)


def _not_found() -> web.Response:
    """Return one identical 404 shape for unknown and disallowed paths."""
    return web.json_response({"error": "not_found"}, status=404)


def _validate_unique(routes: Sequence[CollectionRoute[Any]]) -> None:
    """Refuse duplicate stable names or duplicate paths when building a door."""
    seen_names: set[str] = set()
    seen_paths: set[str] = set()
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


def _matched_canonical(request: web.Request) -> str | None:
    """Return the matched aiohttp resource canonical path, if any."""
    route = request.match_info.route
    resource = getattr(route, "resource", None)
    return getattr(resource, "canonical", None) if resource is not None else None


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


def build_door(
    *,
    routes: Sequence[CollectionRoute[Any]],
    identify: Identify,
    record: RecordRead,
    trace_id: TraceId,
) -> web.Application:
    """Build an authenticated aiohttp application serving declared v1 routes and /v1/contract."""
    _validate_unique(routes)
    contract_doc = build_contract_document(routes)
    callers_by_path: dict[str, frozenset[CallerKind]] = {}
    for route in routes:
        callers_by_path[route.list_path] = route.callers
        if route.item_path is not None:
            callers_by_path[route.item_path] = route.callers

    @web.middleware
    async def _authenticate(
        request: web.Request,
        handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
    ) -> web.StreamResponse:
        try:
            candidate = identify(request.headers.get("Authorization"))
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
            canonical = _matched_canonical(request)
            allowed = callers_by_path.get(canonical) if canonical is not None else None
            if allowed is not None and caller.kind not in allowed:
                return _not_found()
            raise

    app = web.Application(middlewares=[_authenticate])

    async def _contract(_request: web.Request) -> web.Response:
        return web.json_response(contract_doc)

    app.router.add_get(CONTRACT_PATH, _contract)
    for route in routes:
        app.router.add_get(
            route.list_path,
            _make_list_view(route, record=record, trace_id=trace_id),
        )
        if route.item_path is not None:
            app.router.add_get(
                route.item_path,
                _make_item_view(route, record=record, trace_id=trace_id),
            )
    return app
