"""The declared `GET /v1/voice/calls` route: one live call, held open as a WebSocket for as long as
it lasts. The door says who calls and whether they may, and hands the open line on; what travels on
it is the voice area's own."""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any

from aiohttp import WSCloseCode, web
from pydantic import TypeAdapter

from nora.domain.api import Caller, CallerKind

from .body import CALLER_KEY, COOKIE_AUTH_KEY, REIDENTIFY_KEY, proves_same_origin
from .envelope import UNAUTHORIZED_RESPONSE, UNIDENTIFIED_SCHEMA
from .responses import bad_request, not_found, unavailable_auth

log = logging.getLogger("nora.web.v1")

CALLS_PATH = "/v1/voice/calls"

#: Whether this person may call now; None when it cannot be told.
MayCall = Callable[[str], Awaitable[bool | None]]
#: Carries the open line of one person until either side ends it.
Carry = Callable[[str, web.WebSocketResponse], Awaitable[None]]


@dataclass(frozen=True)
class CallRoute:
    """One person's live call. `from_page` and `to_page` are what its text messages may be."""

    may_call: MayCall
    carry: Carry
    from_page: TypeAdapter[Any]
    to_page: TypeAdapter[Any]
    max_message_bytes: int
    #: How often the caller is asked for again: an ended session ends the call.
    check_seconds: float = 10.0
    check_timeout: float = 5.0
    callers: frozenset[CallerKind] = field(default=frozenset({CallerKind.PERSON}))
    stable_name: str = "calls"
    path: str = CALLS_PATH


def register_call_route(
    app: web.Application, route: CallRoute | None, *, portal_origin: str | None,
) -> None:
    """Serve the line on `app`, if declared. A browser sends the session's cookie with a WebSocket
    of any page, so one opened by it must prove it comes from `portal_origin`."""
    if route is None:
        return
    open_lines: set[web.WebSocketResponse] = set()

    async def _handle(request: web.Request) -> web.StreamResponse:
        caller: Caller = request[CALLER_KEY]
        if caller.kind not in route.callers or caller.person_id is None:
            return not_found()
        if request.query or not web.WebSocketResponse().can_prepare(request).ok:
            return bad_request()
        if request[COOKIE_AUTH_KEY] and not proves_same_origin(request, portal_origin):
            return web.json_response({"error": "forbidden"}, status=403)
        try:
            allowed = await route.may_call(caller.person_id)
        except Exception as exc:  # noqa: BLE001 — an access question left open is no yes
            log.error("a call could not be admitted: %s", type(exc).__name__)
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
                route.carry(caller.person_id, line),
                _still_there(route, caller.person_id, request[REIDENTIFY_KEY]))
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
                log.error("a call's line ended on %s", type(exc).__name__)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _still_there(
    route: CallRoute, person_id: str, reidentify: Callable[[], Any],
) -> None:
    """Return once the session or the leave to call is gone, or two checks in a row failed."""
    missed = 0
    while missed < 2:
        await asyncio.sleep(route.check_seconds)
        try:
            async with asyncio.timeout(route.check_timeout):
                found = reidentify()
                caller = await found if inspect.isawaitable(found) else found
                if caller is None or caller.person_id != person_id:
                    return
                allowed = await route.may_call(person_id)
        except Exception:  # noqa: BLE001 — unknown, asked once more before the call ends
            missed += 1
            continue
        if allowed is False:
            return
        missed = missed + 1 if allowed is None else 0


def add_call_path(paths: dict[str, Any], schemas: dict[str, Any], route: CallRoute) -> None:
    """Describe the line in the contract document. OpenAPI has no word for a WebSocket, so its two
    directions stand beside the request that opens it."""
    said: dict[str, dict[str, str]] = {}
    for direction, adapter in (("from_page", route.from_page), ("to_page", route.to_page)):
        mode: Any = "validation" if direction == "from_page" else "serialization"
        schema = adapter.json_schema(
            ref_template=f"#/components/schemas/calls.{direction}.{{model}}", mode=mode)
        for name, shape in schema.pop("$defs", {}).items():
            schemas[f"calls.{direction}.{name}"] = shape
        schemas[f"calls.{direction}"] = schema
        said[direction] = {"$ref": f"#/components/schemas/calls.{direction}"}
    error = {"application/json": {"schema": UNIDENTIFIED_SCHEMA}}
    paths[route.path] = {
        "get": {
            "operationId": f"open_{route.stable_name}",
            "summary": "Talk with Nora aloud over a WebSocket that is open while the call lasts.",
            "x-nora-name": route.stable_name,
            "x-nora-callers": sorted(caller.value for caller in route.callers),
            "x-nora-kind": "call",
            "x-nora-messages": said,
            "description": "Binary messages are sound, 16 bits a sample, one channel, the low "
                           "byte first: 16,000 samples a second to Nora and 24,000 from her. Text "
                           "messages are JSON, as `x-nora-messages` says for each direction. "
                           "Send nothing before `opened`. A second call of the same person ends "
                           "the first.",
            "responses": {
                "101": {"description": "The line is open."},
                "400": {"description": "Not a WebSocket request, or unexpected parameters.",
                        "content": error},
                "401": UNAUTHORIZED_RESPONSE,
                "403": {"description": "A browser session whose request does not prove it comes "
                                       "from the portal's own origin.", "content": error},
                "404": {"description": "Calls are not offered to this person.", "content": error},
                "503": {"description": "The caller or access check failed.", "content": error},
            },
        },
    }
