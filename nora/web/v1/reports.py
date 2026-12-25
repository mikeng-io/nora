"""A declared `POST /v1/{contract}/{collection}` by which a caller's own program says how it fares:
its handler and its contract entry. Nothing in Nora changes, so it keeps no actor and no record."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from aiohttp import web
from pydantic import BaseModel, ValidationError

from nora.domain.api import CallerKind, ContractName

from .body import CALLER_KEY, COOKIE_AUTH_KEY, proves_same_origin, read_bounded_body
from .envelope import UNAUTHORIZED_RESPONSE, UNIDENTIFIED_SCHEMA, register_envelope_schema
from .responses import bad_request, not_found
from .routes import check_summary

log = logging.getLogger("nora.web.v1")


@dataclass(frozen=True)
class ReportRoute:
    """One kind of report. `take` is given the body alone, never who sent it, and must not wait."""

    contract: ContractName
    collection: str
    stable_name: str
    body_type: type[BaseModel]
    take: Callable[[Any], None]
    max_body_bytes: int
    description: str
    callers: frozenset[CallerKind] = field(default=frozenset({CallerKind.PERSON}))
    #: What sending one says, in one sentence of the contract document.
    summary: str = field(kw_only=True)

    def __post_init__(self) -> None:
        check_summary(self.summary, of=f"report {self.stable_name!r}")

    @property
    def path(self) -> str:
        return f"/v1/{self.contract.value}/{self.collection}"


def _make_view(route: ReportRoute, portal_origin: str | None) -> Any:
    async def _handle(request: web.Request) -> web.Response:
        if request[CALLER_KEY].kind not in route.callers:
            return not_found()
        if request[COOKIE_AUTH_KEY] and not proves_same_origin(request, portal_origin):
            return web.json_response({"error": "forbidden"}, status=403)
        if request.query:
            return bad_request()
        raw = await read_bounded_body(request, limit=route.max_body_bytes)
        if raw is None:
            return web.json_response({"error": "payload_too_large"}, status=413)
        try:
            report = route.body_type.model_validate_json(raw)
        except ValidationError:
            return bad_request()
        try:
            route.take(report)
        except Exception as exc:  # noqa: BLE001 — what becomes of a report is not the caller's
            log.error("api report not taken: %s error=%s", route.stable_name, type(exc).__name__)
        return web.Response(status=204)

    return _handle


def register_report_routes(
    app: web.Application, reports: Sequence[ReportRoute], *, portal_origin: str | None,
) -> None:
    """Serve each report on `app`; from a browser session only out of `portal_origin`'s pages."""
    for route in reports:
        app.router.add_post(route.path, _make_view(route, portal_origin))


def add_report_paths(
    paths: dict[str, Any], schemas: dict[str, Any], reports: Sequence[ReportRoute],
) -> None:
    """Describe each report in the contract document."""
    error = {"application/json": {"schema": UNIDENTIFIED_SCHEMA}}
    for route in reports:
        body = register_envelope_schema(schemas, f"{route.stable_name}.report", route.body_type)
        paths[route.path] = {
            "post": {
                "operationId": f"report_{route.stable_name}",
                "summary": route.summary,
                "x-nora-contract": route.contract.value,
                "x-nora-collection": route.collection,
                "x-nora-name": route.stable_name,
                "x-nora-callers": sorted(caller.value for caller in route.callers),
                "x-nora-kind": "report",
                "description": route.description,
                "requestBody": {
                    "required": True, "content": {"application/json": {"schema": body}}},
                "responses": {
                    "204": {"description": "Well formed. It says nothing of what became of it."},
                    "400": {"description": "Not of this shape.", "content": error},
                    "401": UNAUTHORIZED_RESPONSE,
                    "403": {"description": "A browser session whose request does not prove it "
                                           "comes from the portal's own origin.",
                            "content": error},
                    "413": {"description": "Request body too large.", "content": error},
                    "503": {"description": "The check of who is calling could not be made.",
                            "content": error},
                },
            },
        }
