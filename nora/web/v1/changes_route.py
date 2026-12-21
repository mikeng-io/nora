"""The declared `GET /v1/changes` route: its handler, its door hooks and its contract entry."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from aiohttp import web
from pydantic import BaseModel, ConfigDict

from nora.domain.api import Caller, CallerKind, ContractName

from .changes import ChangeHub, Reidentify
from .envelope import SCHEMA_REF_TEMPLATE, UNAUTHORIZED_RESPONSE, UNIDENTIFIED_SCHEMA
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


class ChangeNotice(BaseModel):
    """The one shape a stream's `data:` line carries."""

    model_config = ConfigDict(extra="forbid")

    contract: ContractName
    collection: str
    kind: Literal["content_changed"]


@dataclass(frozen=True)
class ChangesRoute:
    """The live change stream, with the hooks that open and close its listener with the door."""

    hub: ChangeHub
    start: Hook
    stop: Hook
    callers: frozenset[CallerKind] = field(default=frozenset({CallerKind.PERSON}))
    stable_name: str = "changes"
    path: str = CHANGES_PATH


def changes_callers_for_path(path: str, route: ChangesRoute | None) -> frozenset[CallerKind] | None:
    """The callers of `path` when it is the change stream, else None."""
    return route.callers if route is not None and path == route.path else None


def register_changes_route(
    app: web.Application, route: ChangesRoute | None, *, caller_key: str, reidentify_key: str,
) -> None:
    """Serve the stream on `app`, if declared; its listener opens with the door and closes first."""
    if route is None:
        return

    async def _handle(request: web.Request) -> web.StreamResponse:
        caller: Caller = request[caller_key]
        if caller.kind not in route.callers:
            return not_found()
        if request.query:
            return bad_request()
        reidentify: Reidentify = request[reidentify_key]
        stream = route.hub.open(caller, reidentify)
        if stream is None:
            return unavailable_auth()
        try:
            response = web.StreamResponse(status=200, headers=_HEADERS)
            await response.prepare(request)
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


def add_changes_path(paths: dict[str, Any], schemas: dict[str, Any], route: ChangesRoute) -> None:
    """Describe the stream in the contract document."""
    raw = ChangeNotice.model_json_schema(ref_template=SCHEMA_REF_TEMPLATE)
    schemas["changes.notice"] = raw
    error = {"application/json": {"schema": UNIDENTIFIED_SCHEMA}}
    paths[route.path] = {
        "get": {
            "operationId": f"stream_{route.stable_name}",
            "x-nora-name": route.stable_name,
            "x-nora-callers": sorted(caller.value for caller in route.callers),
            "x-nora-kind": "changes",
            "responses": {
                "200": {
                    "description": "Server-sent events: each `data:` line is one notice; "
                                   "comment lines keep the connection open.",
                    "content": {"text/event-stream": {
                        "schema": {"$ref": "#/components/schemas/changes.notice"},
                    }},
                },
                "400": {"description": "Unexpected query parameters.", "content": error},
                "401": UNAUTHORIZED_RESPONSE,
                "503": {"description": "Not listening, at a limit, or the caller check failed.",
                        "content": error},
            },
        },
    }
