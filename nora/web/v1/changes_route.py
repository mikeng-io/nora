"""The declared `GET /v1/changes` route: its handler, its door hooks and its contract entry."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager, nullcontext
from dataclasses import dataclass, field
from typing import Any

from aiohttp import web

from nora.domain.api import Caller, CallerKind, ContractName
from nora.domain.changes import CHANGE_SHAPES, ChangeKind

from .body import CALLER_KEY, COOKIE_AUTH_KEY, REIDENTIFY_KEY, proves_same_origin
from .changes import ChangeHub, Reidentify
from .envelope import UNAUTHORIZED_RESPONSE, UNIDENTIFIED_SCHEMA
from .responses import bad_request, not_found, unavailable_auth

CHANGES_PATH = "/v1/changes"
_HEADERS = {
    "Content-Type": "text/event-stream",
    "Cache-Control": "private, no-store",
    "Cross-Origin-Resource-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
    "X-Accel-Buffering": "no",
}
Hook = Callable[[], Awaitable[None]]
#: Entered with a person and whether their browser hung up, while it holds the stream.
LookedAt = Callable[[str, Callable[[], bool]], AbstractAsyncContextManager[None]]


@dataclass(frozen=True)
class ChangesRoute:
    """The live change stream, with the hooks that open and close its listener with the door, and
    `looked_at`, told of each stream a browser holds, since a portal holds one only while seen."""

    hub: ChangeHub
    start: Hook
    stop: Hook
    looked_at: LookedAt | None = None
    callers: frozenset[CallerKind] = field(default=frozenset({CallerKind.PERSON}))
    stable_name: str = "changes"
    path: str = CHANGES_PATH

    def __post_init__(self) -> None:
        if CallerKind.MCP in self.callers:
            raise ValueError("live changes are never opened to an MCP client")


def register_changes_route(
    app: web.Application, route: ChangesRoute | None, *, portal_origin: str | None,
) -> None:
    """Serve the stream on `app`, if declared; its listener opens with the door and closes first.
    A stream opened by a browser session needs proof it comes from `portal_origin`, because the
    cookie also rides a cross-site navigation and would take that person's stream slots."""
    if route is None:
        return

    async def _handle(request: web.Request) -> web.StreamResponse:
        caller: Caller = request[CALLER_KEY]
        if caller.kind not in route.callers:
            return not_found()
        if request.query or request.body_exists:
            return bad_request()
        if request[COOKIE_AUTH_KEY] and not proves_same_origin(request, portal_origin):
            return web.json_response({"error": "forbidden"}, status=403)
        reidentify: Reidentify = request[REIDENTIFY_KEY]
        stream = await route.hub.open(caller, reidentify)  # headers only after its baseline
        if stream is None:
            return unavailable_auth()
        try:
            response = web.StreamResponse(status=200, headers=_HEADERS)
            await response.prepare(request)
            looked = nullcontext() if route.looked_at is None or not request[COOKIE_AUTH_KEY] \
                else route.looked_at(stream.person_id, lambda: _hung_up(request))
            async with looked:
                await stream.run(response.write)
        finally:
            route.hub.release(stream)
        return response

    async def _start(_app: web.Application) -> None:
        await route.start()

    async def _stop(_app: web.Application) -> None:
        await route.hub.shutdown()
        await route.stop()

    app.router.add_get(route.path, _handle, allow_head=False)
    app.on_startup.append(_start)
    app.on_shutdown.append(_stop)


def _hung_up(request: web.Request) -> bool:
    return request.transport is None or request.transport.is_closing()


def _notice_schemas() -> dict[str, dict[str, Any]]:
    """One notice for each contract that publishes changes, with every collection it names."""
    named: dict[ContractName, set[str]] = {}
    for shape in CHANGE_SHAPES.values():
        named.setdefault(shape.contract, set()).update(shape.collections)
    return {f"changes.{contract.value}_notice": {
        "type": "object",
        "description": f"One `data:` line of the stream: something in `{contract.value}` changed.",
        "additionalProperties": False,
        "properties": {
            "contract": {"type": "string", "const": contract.value},
            "collection": {"type": "string", "enum": sorted(collections)},
            "kind": {"type": "string", "enum": [kind.value for kind in ChangeKind]},
        },
        "required": ["contract", "collection", "kind"],
    } for contract, collections in named.items()}


def add_changes_path(paths: dict[str, Any], schemas: dict[str, Any], route: ChangesRoute) -> None:
    """Describe the stream in the contract document."""
    notices = _notice_schemas()
    schemas.update(notices)
    error = {"application/json": {"schema": UNIDENTIFIED_SCHEMA}}
    paths[route.path] = {
        "get": {
            "operationId": f"stream_{route.stable_name}",
            "summary": "Hold a stream open that says when something the caller may see changed.",
            "x-nora-name": route.stable_name,
            "x-nora-callers": sorted(caller.value for caller in route.callers),
            "x-nora-kind": "changes",
            "description": "Open the stream first, then read: a change after that read is "
                           "noticed. `access_changed` means what you may see changed: hide "
                           "that collection now and show only what the next read returns.",
            "responses": {
                "200": {
                    "description": "Server-sent events: each `data:` line is one notice; "
                                   "comment lines keep the connection open.",
                    "content": {"text/event-stream": {
                        "schema": {"anyOf": [
                            {"$ref": f"#/components/schemas/{name}"} for name in notices]},
                    }},
                },
                "400": {"description": "Unexpected query parameters or a body.", "content": error},
                "401": UNAUTHORIZED_RESPONSE,
                "403": {"description": "A browser session whose request does not prove it comes "
                                       "from the portal's own origin.", "content": error},
                "503": {"description": "Not listening, at a limit, or the caller or access "
                                       "check failed.",
                        "content": error},
            },
        },
    }
