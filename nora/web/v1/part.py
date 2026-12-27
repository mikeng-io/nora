"""One process's own part of Nora's API (docs/design/api/README.md «One standard, many servers»):
a door that knows its registered callers and serves what the process is given to serve."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from aiohttp import web

from nora.domain.api import Caller, ContractName

from .blobs import BlobRoute
from .door import CloseHook, build_door
from .line_route import LineRoute
from .operations import OperationRoute, RecordOperation
from .routes import CollectionRoute, RecordRead, TraceId
from .services import Services, service_reach

RootHandler = Callable[[web.Request], Awaitable[web.StreamResponse]]


def build_service_door(
    *, services: Services, routes: Sequence[CollectionRoute[Any]], record: RecordRead,
    trace_id: TraceId, operations: Sequence[OperationRoute] = (),
    record_operation: RecordOperation | None = None, blobs: Sequence[BlobRoute] = (),
    operator: Callable[[str | None], Caller | None] | None = None,
    on_close: Sequence[CloseHook] = (), about: str | None = None, line: LineRoute | None = None,
) -> web.Application:
    """A door for registered `services`, each within its registration, and for the operator, whom
    `services` knows by a recogniser or `operator` by another check."""
    services.check_served(operations, (
        *(f"{route.contract.value}.{route.collection}" for route in routes),
        *(f"{blob.contract.value}.blobs" for blob in blobs),
        *(() if line is None else (".".join(line.path.split("/")[2:4]),))))

    def _identify(authorization: str | None) -> Caller | None:
        known = None if operator is None else operator(authorization)
        return known or services.identify(authorization)

    app = build_door(
        routes=routes, identify=_identify, record=record, trace_id=trace_id,
        operations=operations, record_operation=record_operation, blobs=blobs, on_close=on_close,
        about=about, line=line)
    app.middlewares.append(service_reach)
    return app


def build_part(
    *, services: Services, health: CollectionRoute[Any], record: RecordRead, trace_id: TraceId,
    routes: Sequence[CollectionRoute[Any]] = (), operations: Sequence[OperationRoute] = (),
    record_operation: RecordOperation | None = None, blobs: Sequence[BlobRoute] = (),
    root: Mapping[str, RootHandler] | None = None, on_close: Sequence[CloseHook] = (),
    about: str | None = None, line: LineRoute | None = None,
) -> web.Application:
    """The part of a process beside Nora: its own `health` (`measured_health_route`) and what else
    it serves. `root` holds its liveness, readiness and metrics, which ask for no caller; `about`
    is what its document says the process is."""
    if (health.contract, health.collection) != (ContractName.SYSTEM, "health"):
        raise ValueError("a part serves `system` `health` for itself")
    at_root = dict(root or {})
    if any(not path.startswith("/") or path.startswith("/v1") for path in at_root):
        raise ValueError("only a path outside /v1 is open without a caller")
    app = build_service_door(
        services=services, routes=(health, *routes), operations=operations, blobs=blobs,
        record=record, record_operation=record_operation, trace_id=trace_id, on_close=on_close,
        about=about, line=line)

    @web.middleware
    async def _open(request: web.Request, handler: RootHandler) -> web.StreamResponse:
        answer = at_root.get(request.path) if request.method in ("GET", "HEAD") else None
        return await (answer or handler)(request)

    app.middlewares.insert(0, _open)
    return app
