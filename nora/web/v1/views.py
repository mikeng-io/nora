"""Read views of the v1 door: list, item, sub-collection and query handlers, and their routes."""

from __future__ import annotations

import functools
import json
import logging
from collections.abc import Awaitable, Callable, Iterator, Sequence
from datetime import UTC, datetime
from typing import Any

from aiohttp import web
from pydantic import BaseModel, ValidationError

from nora.domain.api import (
    DEFAULT_PAGE_LIMIT,
    Caller,
    ContractName,
    InvalidCursorError,
    InvalidQueryError,
    ReadOutcome,
    ReadRequest,
    decode_cursor,
)
from nora.domain.asker import asker_is_there

from .blobs import is_there as _is_there
from .body import CALLER_KEY as _CALLER_KEY
from .body import read_bounded_body as _read_bounded_body
from .envelope import serialize_item_read, serialize_list_read, unavailable_envelope
from .outside import Mask, asks_only_what_is_opened
from .query import parse_limit_json as _parse_limit_json
from .query import parse_query_params as _parse_query_params
from .responses import bad_request as _bad_request
from .responses import not_found as _not_found
from .routes import (
    CollectionRoute,
    ItemHandler,
    ListHandler,
    RecordRead,
    TraceId,
)

log = logging.getLogger("nora.web.v1")


def _asked(request: web.Request) -> Iterator[str]:
    """The filters a request names, beside where its page begins and how long it is."""
    return (name for name in request.query if name not in ("cursor", "limit"))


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
    mask: Mask,
) -> web.Response:
    try:
        read = await handler(read_request)
        status, body = serialize_list_read(
            read, item_type=item_type, trace_id=trace_id(),
            outside=mask if read_request.caller.outside else None,
        )
        outcome = read.outcome
    except (InvalidCursorError, InvalidQueryError):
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
    mask: Mask,
) -> web.Response:
    try:
        read = await handler(read_request)
        status, body = serialize_item_read(
            read, item_type=item_type, trace_id=trace_id(),
            outside=mask if read_request.caller.outside else None,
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
    mask: Mask,
) -> Callable[[web.Request], Awaitable[web.Response]]:
    """Build the aiohttp handler for a declared collection list route."""
    list_handler = route.list_handler
    if list_handler is None:
        raise ValueError(f"route {route.stable_name!r} has no list_handler")

    async def _handle(request: web.Request) -> web.Response:
        caller: Caller = request[_CALLER_KEY]
        if caller.kind not in route.callers:
            return _not_found()
        parsed = _parse_query_params(
            request, query_type=route.query_type, paged=route.paged, max_limit=route.max_limit,
        )
        if parsed is None or (caller.outside and not asks_only_what_is_opened(
                route.query_type, _asked(request))):
            return _bad_request()
        params, cursor, limit = parsed
        read_request = ReadRequest(
            caller=caller, params=params, cursor=cursor, limit=limit,
        )
        return await _run_list_handler(
            handler=list_handler,
            item_type=route.item_type,
            read_request=read_request,
            contract=route.contract.value,
            collection=route.collection,
            source=route.stable_name,
            record=record,
            trace_id=trace_id,
            mask=mask,
        )

    return _handle


def _make_item_view(
    route: CollectionRoute[Any],
    *,
    record: RecordRead,
    trace_id: TraceId,
    mask: Mask,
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
        # One item may take a whole file to read. Its own task, so this ends with the request.
        asker_is_there.set(functools.partial(_is_there, request))
        return await _run_item_handler(
            handler=item_handler,
            item_type=route.effective_detail_type,
            read_request=read_request,
            contract=route.contract.value,
            collection=route.collection,
            source=route.stable_name,
            record=record,
            trace_id=trace_id,
            mask=mask,
        )

    return _handle


def _make_sub_list_view(
    route: CollectionRoute[Any],
    *,
    record: RecordRead,
    trace_id: TraceId,
    mask: Mask,
) -> Callable[[web.Request], Awaitable[web.Response]]:
    """Build the aiohttp handler for a declared sub-collection list route."""
    sub = route.sub_collection
    if sub is None:
        raise ValueError(f"route {route.stable_name!r} has no sub_collection")

    async def _handle(request: web.Request) -> web.Response:
        caller: Caller = request[_CALLER_KEY]
        if caller.kind not in route.sub_callers:
            return _not_found()
        parsed = _parse_query_params(
            request, query_type=sub.query_type, paged=sub.paged,
        )
        if parsed is None or (caller.outside and not asks_only_what_is_opened(
                sub.query_type, _asked(request))):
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
            mask=mask,
        )

    return _handle


def _make_sub_item_view(
    route: CollectionRoute[Any],
    *,
    record: RecordRead,
    trace_id: TraceId,
    mask: Mask,
) -> Callable[[web.Request], Awaitable[web.Response]]:
    """Build the aiohttp handler for a declared sub-collection one-item route."""
    sub = route.sub_collection
    if sub is None or sub.item_handler is None:
        raise ValueError(f"route {route.stable_name!r} has no sub_collection item_handler")
    sub_handler = sub.item_handler
    sub_param = sub.item_param

    async def _handle(request: web.Request) -> web.Response:
        caller: Caller = request[_CALLER_KEY]
        if caller.kind not in route.sub_callers:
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
            mask=mask,
        )

    return _handle


def _make_query_view(
    routes: Sequence[CollectionRoute[Any]],
    *,
    record: RecordRead,
    trace_id: TraceId,
    mask: Mask,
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
        if caller.kind not in target.callers or (
                caller.service is not None
                and not caller.service.reads(target.contract, collection)):
            return _not_found()

        cursor: str | None = None
        limit: int | None = None
        if target.paged:
            if "limit" not in parsed:  # absent is the default; an explicit null is refused
                limit = DEFAULT_PAGE_LIMIT
            else:
                limit = _parse_limit_json(parsed.pop("limit"), target.max_limit)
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
        if set(parsed) - set(body_type.model_fields) or (
                caller.outside and not asks_only_what_is_opened(body_type, parsed)):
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
            item_type=target.found_type or target.item_type,
            read_request=read_request,
            contract=target.contract.value,
            collection=target.collection,
            source=target.stable_name,
            record=record,
            trace_id=trace_id,
            mask=mask,
        )

    return _handle


def register_collection_routes(
    app: web.Application,
    declared_routes: tuple[CollectionRoute[Any], ...],
    *,
    record: RecordRead,
    trace_id: TraceId,
    mask: Mask,
) -> None:
    query_groups: dict[ContractName, list[CollectionRoute[Any]]] = {}
    for route in declared_routes:
        if route.list_handler is not None:
            app.router.add_get(
                route.list_path,
                _make_list_view(route, record=record, trace_id=trace_id, mask=mask),
            )
        if route.item_path is not None:
            app.router.add_get(
                route.item_path,
                _make_item_view(route, record=record, trace_id=trace_id, mask=mask),
            )
        if route.sub_list_path is not None:
            app.router.add_get(
                route.sub_list_path,
                _make_sub_list_view(route, record=record, trace_id=trace_id, mask=mask),
            )
        if route.sub_item_path is not None:
            app.router.add_get(
                route.sub_item_path,
                _make_sub_item_view(route, record=record, trace_id=trace_id, mask=mask),
            )
        if route.query_handler is not None:
            query_groups.setdefault(route.contract, []).append(route)
    for contract, group in query_groups.items():
        app.router.add_post(
            f"/v1/{contract.value}/queries",
            _make_query_view(group, record=record, trace_id=trace_id, mask=mask),
        )
