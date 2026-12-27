"""A declared route that is a WebSocket, held open for as long as what it carries lasts. The door
says who opens it and whether they may, and hands the open line on; what travels on it is its
owner's own."""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from aiohttp import WSCloseCode, web
from pydantic import TypeAdapter

from nora.domain.api import Caller, CallerKind

from .body import CALLER_KEY, COOKIE_AUTH_KEY, REIDENTIFY_KEY, proves_same_origin
from .envelope import UNAUTHORIZED_RESPONSE, UNIDENTIFIED_SCHEMA
from .responses import bad_request, not_found, unavailable_auth

log = logging.getLogger("nora.web.v1")

#: Whether this caller may open a line now; None when it cannot be told.
MayOpen = Callable[[Caller], Awaitable[bool | None]]
#: Carries one caller's open line until either side ends it.
Carry = Callable[[Caller, web.WebSocketResponse], Awaitable[None]]


@dataclass(frozen=True)
class LineRoute:
    """One line and what its text messages may be, by the name of each direction."""

    stable_name: str
    path: str
    callers: frozenset[CallerKind]
    may_open: MayOpen
    carry: Carry
    incoming: tuple[str, TypeAdapter[Any]]
    outgoing: tuple[str, TypeAdapter[Any]]
    max_message_bytes: int
    summary: str
    description: str
    not_offered: str
    #: How often the caller is asked for again: an ended session ends the line.
    check_seconds: float = 10.0
    check_timeout: float = 5.0


def register_line_route(
    app: web.Application, route: LineRoute | None, *, portal_origin: str | None,
) -> None:
    """Serve the line on `app`, if declared. A browser sends the session's cookie with a WebSocket
    of any page, so one opened by it must prove it comes from `portal_origin`."""
    if route is None:
        return
    open_lines: set[web.WebSocketResponse] = set()

    async def _handle(request: web.Request) -> web.StreamResponse:
        caller: Caller = request[CALLER_KEY]
        if caller.kind not in route.callers:
            return not_found()
        if request.query or not web.WebSocketResponse().can_prepare(request).ok:
            return bad_request()
        if request[COOKIE_AUTH_KEY] and not proves_same_origin(request, portal_origin):
            return web.json_response({"error": "forbidden"}, status=403)
        try:
            allowed = await route.may_open(caller)
        except Exception as exc:  # noqa: BLE001 — an access question left open is no yes
            log.error("a line could not be admitted: %s", type(exc).__name__)
            allowed = None
        if allowed is None:
            return unavailable_auth()
        if not allowed:
            return not_found()
        line = web.WebSocketResponse(
            max_msg_size=route.max_message_bytes, heartbeat=15.0, compress=False)
        await line.prepare(request)
        open_lines.add(line)
        try:
            await _until_either_ends(
                route.carry(caller, line),
                _still_there(route, caller, request[REIDENTIFY_KEY]))
        finally:
            open_lines.discard(line)
            with suppress(Exception):
                await line.close()
        return line

    async def _stop(_app: web.Application) -> None:
        for line in tuple(open_lines):
            await line.close(code=WSCloseCode.GOING_AWAY)

    app.router.add_get(route.path, _handle, allow_head=False)
    app.on_shutdown.append(_stop)


async def _until_either_ends(*parts: Any) -> None:
    tasks = [asyncio.ensure_future(part) for part in parts]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            if (exc := task.exception()) is not None:
                log.error("a line ended on %s", type(exc).__name__)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _still_there(
    route: LineRoute, opened_by: Caller, reidentify: Callable[[], Any],
) -> None:
    """Return once the session or the leave to open it is gone, or two checks in a row failed."""
    missed = 0
    while missed < 2:
        await asyncio.sleep(route.check_seconds)
        try:
            async with asyncio.timeout(route.check_timeout):
                found = reidentify()
                caller = await found if inspect.isawaitable(found) else found
                if caller is None or (caller.kind, caller.person_id, caller.service) != (
                        opened_by.kind, opened_by.person_id, opened_by.service):
                    return
                allowed = await route.may_open(caller)
        except Exception:  # noqa: BLE001 — unknown, asked once more before the line ends
            missed += 1
            continue
        if allowed is False:
            return
        missed = missed + 1 if allowed is None else 0


def add_line_path(paths: dict[str, Any], schemas: dict[str, Any], route: LineRoute) -> None:
    """Describe the line in the contract document. OpenAPI has no word for a WebSocket, so its two
    directions stand beside the request that opens it."""
    said: dict[str, dict[str, str]] = {}
    ways: tuple[tuple[str, TypeAdapter[Any], Any], ...] = (
        (*route.incoming, "validation"), (*route.outgoing, "serialization"))
    for direction, adapter, mode in ways:
        name = f"{route.stable_name}.{direction}"
        schema = adapter.json_schema(
            ref_template=f"#/components/schemas/{name}.{{model}}", mode=mode)
        for model, shape in schema.pop("$defs", {}).items():
            schemas[f"{name}.{model}"] = shape
        schemas[name] = schema
        said[direction] = {"$ref": f"#/components/schemas/{name}"}
    error = {"application/json": {"schema": UNIDENTIFIED_SCHEMA}}
    by_session = {} if CallerKind.PERSON not in route.callers else {
        "403": {"description": "A browser session whose request does not prove it comes "
                               "from the portal's own origin.", "content": error}}
    paths[route.path] = {
        "get": {
            "operationId": f"open_{route.stable_name}",
            "summary": route.summary,
            "x-nora-name": route.stable_name,
            "x-nora-callers": sorted(caller.value for caller in route.callers),
            "x-nora-kind": "call",
            "x-nora-messages": said,
            "description": route.description,
            "responses": {
                "101": {"description": "The line is open."},
                "400": {"description": "Not a WebSocket request, or unexpected parameters.",
                        "content": error},
                "401": UNAUTHORIZED_RESPONSE,
                **by_session,
                "404": {"description": route.not_offered, "content": error},
                "503": {"description": "The caller or access check failed.", "content": error},
            },
        },
    }
