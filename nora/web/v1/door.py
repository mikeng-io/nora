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
from pydantic import BaseModel, ValidationError

from nora.domain.api import (
    DEFAULT_PAGE_LIMIT,
    MAX_PAGE_LIMIT,
    Caller,
    CallerKind,
    ContractName,
    InvalidCursorError,
    ReadOutcome,
    ReadRequest,
    decode_cursor,
)

from .blobs import BlobRoute, is_blob_path, register_blob_routes
from .body import CALLER_KEY as _CALLER_KEY
from .body import COOKIE_AUTH_KEY as _COOKIE_AUTH_KEY
from .body import SIGN_IN_MAX_BODY_BYTES as SIGN_IN_MAX_BODY_BYTES
from .body import read_bounded_body as _read_bounded_body
from .contract import build_contract_document
from .envelope import serialize_item_read, serialize_list_read, unavailable_envelope
from .operations import (
    OperationRoute,
    RecordOperation,
    operation_callers_for_path,
    register_operation_routes,
    validate_operation_routes,
)
from .routes import (
    CONTRACT_PATH,
    CollectionRoute,
    ItemHandler,
    ListHandler,
    RecordRead,
    SignInStep,
    SignInStepResult,
    TraceId,
)

log = logging.getLogger("nora.web.v1")

Identify = Callable[[str | None], Caller | Awaitable[Caller | None] | None]
CloseHook = Callable[[], Awaitable[None]]

_NO_STORE = {"Cache-Control": "no-store"}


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


def _bad_request() -> web.Response:
    """Return a minimal 400 response without echoing request values."""
    return web.json_response({"error": "bad_request"}, status=400)


def _parse_limit_str(raw: str) -> int | None:
    if not raw or not raw.isascii() or not raw.isdigit() or len(raw) > 4:
        return None
    if len(raw) > 1 and raw[0] == "0":
        return None
    value = int(raw)
    return value if 1 <= value <= MAX_PAGE_LIMIT else None


def _parse_limit_json(raw: Any) -> int | None:
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None
    return raw if 1 <= raw <= MAX_PAGE_LIMIT else None


def _parse_query_params(
    request: web.Request,
    *,
    query_type: type[BaseModel] | None,
    paged: bool,
) -> tuple[Any, str | None, int | None] | None:
    """Parse typed query params and paging controls; return None on any malformed or extra key."""
    if len(request.query) != len(set(request.query)):
        return None
    raw = dict(request.query)
    cursor: str | None = None
    limit: int | None = None
    if paged:
        raw_limit = raw.pop("limit", None)
        if raw_limit is None:
            limit = DEFAULT_PAGE_LIMIT
        else:
            limit = _parse_limit_str(raw_limit)
            if limit is None:
                return None
        raw_cursor = raw.pop("cursor", None)
        if raw_cursor is not None:
            try:
                decode_cursor(raw_cursor)
            except InvalidCursorError:
                return None
            cursor = raw_cursor
    if query_type is not None:
        if set(raw) - set(query_type.model_fields):
            return None
        try:
            params: Any = query_type.model_validate(raw)
        except ValidationError:
            return None
        return params, cursor, limit
    if raw:
        return None
    return None, cursor, limit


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
) -> frozenset[CallerKind] | None:
    """Return the allowed caller kinds for a concrete request path, or None if unmatched."""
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
                    return route.callers
                if len(parts) == 3 and parts[2] and sub.item_handler is not None:
                    return route.callers
    if path in query_callers:
        return frozenset(query_callers[path])
    return operation_callers_for_path(path, operations)


async def _run_list_handler(
    *,
    handler: ListHandler[Any],
    item_type: type[BaseModel],
    read_request: ReadRequest,
    contract: str,
    collection: str,
    source: str,
    record: RecordRead,
    trace_id: TraceId,
) -> web.Response:
    try:
        read = await handler(read_request)
        status, body = serialize_list_read(
            read, item_type=item_type, trace_id=trace_id(),
        )
        outcome = read.outcome
    except InvalidCursorError:
        return _bad_request()
    except Exception as exc:  # noqa: BLE001 — fail closed as unavailable, never empty ok
        log.error(
            "api read failed: contract=%s collection=%s error=%s",
            contract,
            collection,
            type(exc).__name__,
        )
        outcome = ReadOutcome.UNAVAILABLE
        status = 503
        body = unavailable_envelope(
            source=source,
            when=datetime.now(UTC),
            trace_id=trace_id(),
        )
    record(contract, collection, outcome.value)
    return web.json_response(body, status=status)


async def _run_item_handler(
    *,
    handler: ItemHandler[Any],
    item_type: type[BaseModel],
    read_request: ReadRequest,
    contract: str,
    collection: str,
    source: str,
    record: RecordRead,
    trace_id: TraceId,
) -> web.Response:
    try:
        read = await handler(read_request)
        status, body = serialize_item_read(
            read, item_type=item_type, trace_id=trace_id(),
        )
        outcome = read.outcome
    except Exception as exc:  # noqa: BLE001 — fail closed as unavailable, never empty ok
        log.error(
            "api item read failed: contract=%s collection=%s error=%s",
            contract,
            collection,
            type(exc).__name__,
        )
        outcome = ReadOutcome.UNAVAILABLE
        status = 503
        body = unavailable_envelope(
            source=source,
            when=datetime.now(UTC),
            trace_id=trace_id(),
        )
    record(contract, collection, outcome.value)
    return web.json_response(body, status=status)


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
        parsed = _parse_query_params(
            request, query_type=route.query_type, paged=route.paged,
        )
        if parsed is None:
            return _bad_request()
        params, cursor, limit = parsed
        read_request = ReadRequest(
            caller=caller, params=params, cursor=cursor, limit=limit,
        )
        return await _run_list_handler(
            handler=route.list_handler,
            item_type=route.item_type,
            read_request=read_request,
            contract=route.contract.value,
            collection=route.collection,
            source=route.stable_name,
            record=record,
            trace_id=trace_id,
        )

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
        if request.query:
            return _bad_request()
        item_id = request.match_info["id"]
        if not item_id.strip():
            return _not_found()
        read_request = ReadRequest(caller=caller, item_id=item_id)
        return await _run_item_handler(
            handler=item_handler,
            item_type=route.effective_detail_type,
            read_request=read_request,
            contract=route.contract.value,
            collection=route.collection,
            source=route.stable_name,
            record=record,
            trace_id=trace_id,
        )

    return _handle


def _make_sub_list_view(
    route: CollectionRoute[Any],
    *,
    record: RecordRead,
    trace_id: TraceId,
) -> Callable[[web.Request], Awaitable[web.Response]]:
    """Build the aiohttp handler for a declared sub-collection list route."""
    sub = route.sub_collection
    if sub is None:
        raise ValueError(f"route {route.stable_name!r} has no sub_collection")

    async def _handle(request: web.Request) -> web.Response:
        caller: Caller = request[_CALLER_KEY]
        if caller.kind not in route.callers:
            return _not_found()
        parsed = _parse_query_params(
            request, query_type=sub.query_type, paged=sub.paged,
        )
        if parsed is None:
            return _bad_request()
        item_id = request.match_info["id"]
        if not item_id.strip():
            return _not_found()
        params, cursor, limit = parsed
        read_request = ReadRequest(
            caller=caller, item_id=item_id, params=params, cursor=cursor, limit=limit,
        )
        return await _run_list_handler(
            handler=sub.list_handler,
            item_type=sub.item_type,
            read_request=read_request,
            contract=route.contract.value,
            collection=sub.name,
            source=sub.stable_name,
            record=record,
            trace_id=trace_id,
        )

    return _handle


def _make_sub_item_view(
    route: CollectionRoute[Any],
    *,
    record: RecordRead,
    trace_id: TraceId,
) -> Callable[[web.Request], Awaitable[web.Response]]:
    """Build the aiohttp handler for a declared sub-collection one-item route."""
    sub = route.sub_collection
    if sub is None or sub.item_handler is None:
        raise ValueError(f"route {route.stable_name!r} has no sub_collection item_handler")
    sub_handler = sub.item_handler
    sub_param = sub.item_param

    async def _handle(request: web.Request) -> web.Response:
        caller: Caller = request[_CALLER_KEY]
        if caller.kind not in route.callers:
            return _not_found()
        if request.query:
            return _bad_request()
        item_id = request.match_info["id"]
        sub_item_id = request.match_info[sub_param]
        if not item_id.strip() or not sub_item_id.strip():
            return _not_found()
        read_request = ReadRequest(
            caller=caller, item_id=item_id, sub_item_id=sub_item_id,
        )
        return await _run_item_handler(
            handler=sub_handler,
            item_type=sub.effective_detail_type,
            read_request=read_request,
            contract=route.contract.value,
            collection=sub.name,
            source=sub.stable_name,
            record=record,
            trace_id=trace_id,
        )

    return _handle


def _make_query_view(
    routes: Sequence[CollectionRoute[Any]],
    *,
    record: RecordRead,
    trace_id: TraceId,
) -> Callable[[web.Request], Awaitable[web.Response]]:
    """Build the aiohttp handler for `POST /v1/{contract}/queries`."""
    by_collection = {route.collection: route for route in routes}
    allowed_callers = frozenset(c for route in routes for c in route.callers)

    async def _handle(request: web.Request) -> web.Response:
        caller: Caller = request[_CALLER_KEY]
        if caller.kind not in allowed_callers:
            return _not_found()
        if request.query:
            return _bad_request()

        raw = await _read_bounded_body(request)
        if raw is None:
            return web.json_response({"error": "payload_too_large"}, status=413)
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return _bad_request()
        if not isinstance(parsed, dict):
            return _bad_request()

        collection = parsed.pop("collection", None)
        if not isinstance(collection, str) or collection not in by_collection:
            return _bad_request()
        target = by_collection[collection]
        if caller.kind not in target.callers:
            return _not_found()

        cursor: str | None = None
        limit: int | None = None
        if target.paged:
            if "limit" not in parsed:  # absent is the default; an explicit null is refused
                limit = DEFAULT_PAGE_LIMIT
            else:
                limit = _parse_limit_json(parsed.pop("limit"))
                if limit is None:
                    return _bad_request()
            raw_cursor = parsed.pop("cursor", None)
            if raw_cursor is not None:
                if not isinstance(raw_cursor, str):
                    return _bad_request()
                try:
                    decode_cursor(raw_cursor)
                except InvalidCursorError:
                    return _bad_request()
                cursor = raw_cursor

        body_type = target.query_body_type
        query_handler = target.query_handler
        if body_type is None or query_handler is None:
            return _bad_request()
        if set(parsed) - set(body_type.model_fields):
            return _bad_request()
        try:
            query_model = body_type.model_validate(parsed)
        except ValidationError:
            return _bad_request()

        read_request = ReadRequest(
            caller=caller, params=query_model, cursor=cursor, limit=limit,
        )
        return await _run_list_handler(
            handler=query_handler,
            item_type=target.item_type,
            read_request=read_request,
            contract=target.contract.value,
            collection=target.collection,
            source=target.stable_name,
            record=record,
            trace_id=trace_id,
        )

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
        return response

    return _handle


def _make_auth_middleware(
    *,
    declared_routes: tuple[CollectionRoute[Any], ...],
    declared_operations: tuple[OperationRoute, ...] = (),
    sign_in_paths: frozenset[str],
    identify: Identify,
    session_cookie: str | None,
    identify_cookie: Identify | None,
    declared_blobs: tuple[BlobRoute, ...] = (),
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
        request[_CALLER_KEY] = caller
        request[_COOKIE_AUTH_KEY] = used_cookie
        try:
            return await handler(request)
        except web.HTTPNotFound:
            return _not_found()
        except web.HTTPMethodNotAllowed:
            allowed = _callers_for_path(request.path, declared_routes, declared_operations)
            allowed = frozenset() if is_blob_path(request.path, declared_blobs) else allowed
            if allowed is not None and caller.kind not in allowed:
                return _not_found()
            raise

    return _authenticate


def _register_collection_routes(
    app: web.Application,
    declared_routes: tuple[CollectionRoute[Any], ...],
    *,
    record: RecordRead,
    trace_id: TraceId,
) -> None:
    query_groups: dict[ContractName, list[CollectionRoute[Any]]] = {}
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
        if route.sub_list_path is not None:
            app.router.add_get(
                route.sub_list_path,
                _make_sub_list_view(route, record=record, trace_id=trace_id),
            )
        if route.sub_item_path is not None:
            app.router.add_get(
                route.sub_item_path,
                _make_sub_item_view(route, record=record, trace_id=trace_id),
            )
        if route.query_handler is not None:
            query_groups.setdefault(route.contract, []).append(route)
    for contract, group in query_groups.items():
        app.router.add_post(
            f"/v1/{contract.value}/queries",
            _make_query_view(group, record=record, trace_id=trace_id),
        )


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
    blobs: Sequence[BlobRoute] = (),
) -> web.Application:
    """Build an authenticated aiohttp application serving declared v1 routes and /v1/contract."""
    declared_routes = tuple(routes)
    declared_steps = tuple(sign_in_steps)
    declared_operations = tuple(operations)
    _validate_unique(declared_routes, declared_steps, declared_operations)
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
    contract_doc = build_contract_document(
        declared_routes, sign_in_steps=declared_steps, operations=declared_operations,
        blobs=blobs,
    )

    auth_middleware = _make_auth_middleware(
        declared_routes=declared_routes,
        declared_operations=declared_operations,
        sign_in_paths=sign_in_paths,
        identify=identify,
        session_cookie=session_cookie,
        identify_cookie=identify_cookie,
        declared_blobs=tuple(blobs),
    )
    app = web.Application(middlewares=[auth_middleware])

    async def _contract(_request: web.Request) -> web.Response:
        return web.json_response(contract_doc)

    app.router.add_get(CONTRACT_PATH, _contract)
    _register_collection_routes(app, declared_routes, record=record, trace_id=trace_id)
    register_operation_routes(
        app,
        declared_operations,
        portal_origin=validated_origin,
        record_read=record,
        record_operation=record_operation,
        trace_id=trace_id,
    )
    register_blob_routes(app, blobs, _CALLER_KEY, record, trace_id)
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
