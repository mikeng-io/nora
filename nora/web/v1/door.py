"""HTTP door for Nora's v1 API: authentication middleware, path rules and app assembly."""

from __future__ import annotations

import functools
import inspect
import json
import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import Any
from urllib.parse import urlsplit

from aiohttp import web

from nora.domain.api import Caller, CallerKind, ContractName
from nora.domain.room_hold import RoomHolds

from .blobs import BlobRoute, is_blob_path, register_blob_routes
from .body import CALLER_KEY as _CALLER_KEY
from .body import COOKIE_AUTH_KEY as _COOKIE_AUTH_KEY
from .body import REIDENTIFY_KEY as _REIDENTIFY_KEY
from .body import SIGN_IN_MAX_BODY_BYTES as SIGN_IN_MAX_BODY_BYTES
from .changes_route import ChangesRoute, register_changes_route
from .contract import build_contract_document
from .line_route import LineRoute, register_line_route
from .operations import (
    OperationRoute,
    RecordOperation,
    RecordUse,
    operation_callers_for_path,
    register_operation_routes,
    validate_operation_routes,
)
from .outside import Mask, no_mask
from .reports import ReportRoute, register_report_routes
from .responses import not_found as _not_found
from .responses import unauthorized as _unauthorized
from .responses import unavailable_auth as _unavailable_auth
from .routes import CONTRACT_PATH, CollectionRoute, RecordRead, SignInStep, TraceId
from .sign_in import ReplacedSession
from .sign_in import make_sign_in_view as _make_sign_in_view
from .views import register_collection_routes as _register_collection_routes

log = logging.getLogger("nora.web.v1")

Identify = Callable[[str | None], Caller | Awaitable[Caller | None] | None]
CloseHook = Callable[[], Awaitable[None]]


def validate_portal_origin(origin: str) -> str:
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
    operations: Sequence[OperationRoute] = (),
) -> None:
    """Refuse duplicate stable names, duplicate steps or duplicate paths when building a door."""
    seen_names: set[str] = set()
    seen_paths: set[str] = {CONTRACT_PATH}
    query_contracts: set[ContractName] = set()
    for route in routes:
        if route.stable_name in seen_names:
            raise ValueError(f"duplicate route stable name: {route.stable_name!r}")
        seen_names.add(route.stable_name)
        for path in (
            route.list_path,
            route.item_path,
            route.sub_list_path,
            route.sub_item_path,
        ):
            if path is None:
                continue
            if path in seen_paths:
                raise ValueError(f"duplicate route path: {path!r}")
            seen_paths.add(path)
        if route.sub_collection is not None:
            if route.sub_collection.stable_name in seen_names:
                raise ValueError(
                    f"duplicate route stable name: {route.sub_collection.stable_name!r}"
                )
            seen_names.add(route.sub_collection.stable_name)
        if route.query_handler is not None:
            query_contracts.add(route.contract)
    for contract in query_contracts:
        qpath = f"/v1/{contract.value}/queries"
        if qpath in seen_paths:
            raise ValueError(f"duplicate route path: {qpath!r}")
        seen_paths.add(qpath)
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
    validate_operation_routes(operations, seen_names=seen_names, seen_paths=seen_paths)


def _callers_for_path(
    path: str,
    routes: Sequence[CollectionRoute[Any]],
    operations: Sequence[OperationRoute] = (),
    changes: ChangesRoute | None = None, line: LineRoute | None = None,
) -> frozenset[CallerKind] | None:
    """Return the allowed caller kinds for a concrete request path, or None if unmatched."""
    if changes is not None and path == changes.path:
        return changes.callers
    if line is not None and path == line.path:
        return line.callers
    query_callers: dict[str, set[CallerKind]] = {}
    for route in routes:
        if route.query_path is not None:
            query_callers.setdefault(route.query_path, set()).update(route.callers)
        if path == route.list_path:
            return route.callers
        if path.startswith(route.list_path + "/"):
            parts = path[len(route.list_path) + 1 :].split("/")
            if len(parts) == 1 and parts[0] and route.item_path is not None:
                return route.callers
            sub = route.sub_collection
            if sub is not None and parts[0] and len(parts) >= 2 and parts[1] == sub.name:
                if len(parts) == 2:
                    return route.sub_callers
                if len(parts) == 3 and parts[2] and sub.item_handler is not None:
                    return route.sub_callers
    if path in query_callers:
        return frozenset(query_callers[path])
    return operation_callers_for_path(path, operations)


def _make_auth_middleware(
    *,
    declared_routes: tuple[CollectionRoute[Any], ...],
    declared_operations: tuple[OperationRoute, ...] = (),
    sign_in_paths: frozenset[str],
    identify: Identify,
    session_cookie: str | None,
    identify_cookie: Identify | None,
    declared_blobs: tuple[BlobRoute, ...] = (), changes: ChangesRoute | None = None,
    line: LineRoute | None = None,
) -> Any:
    @web.middleware
    async def _authenticate(
        request: web.Request,
        handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
    ) -> web.StreamResponse:
        auth_headers = request.headers.getall("Authorization", [])
        cookie_value = None if session_cookie is None else request.cookies.get(session_cookie)
        if len(auth_headers) > 1 or (cookie_value is not None and auth_headers):
            return _unauthorized()  # the public door never takes both, even to sign in
        if request.method == "POST" and request.path in sign_in_paths:
            return await handler(request)
        authorization = auth_headers[0] if auth_headers else None
        used_cookie = False
        if session_cookie is not None and identify_cookie is not None:
            if cookie_value is not None:
                authenticator = identify_cookie
                presented: str | None = cookie_value
                used_cookie = True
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
        request[_CALLER_KEY], request[_COOKIE_AUTH_KEY] = caller, used_cookie
        request[_REIDENTIFY_KEY] = lambda: authenticator(presented)  # the token stays in here
        try:
            return await handler(request)
        except web.HTTPNotFound:
            return _not_found()
        except web.HTTPMethodNotAllowed:
            if caller.outside:
                return _not_found()  # it is told of no path that is not in its own contract
            allowed = _callers_for_path(
                request.path, declared_routes, declared_operations, changes, line)
            allowed = frozenset() if is_blob_path(request.path, declared_blobs) else allowed
            if allowed is not None and caller.kind not in allowed:
                return _not_found()
            raise

    return _authenticate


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
    operations: Sequence[OperationRoute] = (),
    record_operation: RecordOperation | None = None,
    blobs: Sequence[BlobRoute] = (), changes: ChangesRoute | None = None,
    identities: RoomHolds | None = None,
    reports: Sequence[ReportRoute] = (), about: str | None = None,
    replaced: ReplacedSession | None = None, line: LineRoute | None = None,
    mask: Mask = no_mask, record_use: RecordUse | None = None,
) -> web.Application:
    """An authenticated aiohttp application of these v1 routes and /v1/contract. `identities` holds
    a shared operation path's identities for every process serving it; `mask` takes coordinates out
    of what an MCP client is told, and `record_use` is told of each operation one submits."""
    declared_routes = tuple(routes)
    declared_steps = tuple(sign_in_steps)
    declared_operations = tuple(operations)
    _validate_unique(declared_routes, declared_steps, declared_operations)
    if (session_cookie is None) != (identify_cookie is None):
        raise ValueError("session_cookie and identify_cookie must be set together")
    validated_origin: str | None = None
    if portal_origin is not None:
        validated_origin = validate_portal_origin(portal_origin)
    if declared_steps:
        if validated_origin is None:
            raise ValueError("sign-in steps require a configured portal_origin")
        if session_cookie is None:
            raise ValueError("sign-in steps require a session_cookie")

    sign_in_paths = frozenset(s.path for s in declared_steps if not s.needs_session)
    describe = functools.partial(
        build_contract_document, declared_routes, sign_in_steps=declared_steps,
        operations=declared_operations, blobs=blobs, changes=changes, reports=reports, line=line,
        session_cookie=session_cookie, about=about)
    contract_doc = describe()
    # What was granted differs from client to client, and few are ever asked for.
    outside_doc = functools.lru_cache(maxsize=32)(
        lambda granted: json.dumps(describe(granted=granted)))

    auth_middleware = _make_auth_middleware(
        declared_routes=declared_routes,
        declared_operations=declared_operations,
        sign_in_paths=sign_in_paths,
        identify=identify,
        session_cookie=session_cookie,
        identify_cookie=identify_cookie,
        declared_blobs=tuple(blobs),
        changes=changes,
        line=line,
    )
    app = web.Application(middlewares=[auth_middleware])

    async def _contract(request: web.Request) -> web.Response:
        caller: Caller = request[_CALLER_KEY]
        if caller.outside:
            return web.json_response(text=outside_doc(caller.kinds or frozenset()))
        return web.json_response(contract_doc)

    app.router.add_get(CONTRACT_PATH, _contract)
    _register_collection_routes(app, declared_routes, record=record, trace_id=trace_id,
                                mask=mask)
    register_operation_routes(
        app,
        declared_operations,
        portal_origin=validated_origin,
        record_read=record,
        record_operation=record_operation,
        trace_id=trace_id,
        identities=identities,
        session_cookie=session_cookie,
        mask=mask,
        record_use=record_use,
    )
    register_blob_routes(app, blobs, _CALLER_KEY, record, trace_id, mask=mask,
                         portal_origin=validated_origin)
    register_changes_route(app, changes, portal_origin=validated_origin)
    register_line_route(app, line, portal_origin=validated_origin)
    register_report_routes(app, reports, portal_origin=validated_origin)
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
                    replaced=replaced,
                ),
            )

    if on_close:
        close_hooks = tuple(on_close)

        async def _shutdown(_app: web.Application) -> None:
            for hook in close_hooks:
                await hook()

        app.on_shutdown.append(_shutdown)

    return app
