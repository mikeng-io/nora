"""Composition root for Nora's private v1 API door."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

from aiohttp import web

from nora.domain.api import Caller
from nora.obs.health import serve
from nora.obs.health_api import health_route
from nora.obs.metrics import Metrics
from nora.obs.tracing import current_trace_id, instrument_aiohttp_app
from nora.people import OPERATOR_TOKEN_ENV, identify_operator
from nora.web.v1 import CollectionRoute, build_door

log = logging.getLogger("nora.app.api")

PRIVATE_API_HOST = "127.0.0.1"
PRIVATE_API_PORT = 9110
PRIVATE_API_BASE_URL = f"http://{PRIVATE_API_HOST}:{PRIVATE_API_PORT}"


def build_private_door(
    *,
    routes: Sequence[CollectionRoute[Any]],
    metrics: Metrics,
    token: str,
) -> web.Application:
    """Build the instrumented private door over the routes it is given."""

    def _identify(authorization: str | None) -> Caller | None:
        return identify_operator(authorization, token=token)

    def _record(contract: str, collection: str, outcome: str) -> None:
        metrics.inc(
            "nora_api_reads_total",
            contract=contract,
            collection=collection,
            outcome=outcome,
        )

    app = build_door(
        routes=routes,
        identify=_identify,
        record=_record,
        trace_id=current_trace_id,
    )
    instrument_aiohttp_app(app)
    return app


def private_routes(deps: Any) -> tuple[CollectionRoute[Any], ...]:
    """Every route the private door serves, gathered from its owners."""
    return (
        health_route(
            adapters=deps.registry.adapters,
            registry=deps.registry,
            store=deps.audit,
            doctrine_store=deps.doctrine_store,
        ),
    )


async def open_private_door(
    deps: Any,
    *,
    token: str,
    port: int = PRIVATE_API_PORT,
) -> web.AppRunner | None:
    """Open the private door when there is an operator token. A port it cannot have leaves the
    door closed and Nora running: nobody's conversation depends on it."""
    if not token:
        log.info("private api door not opened: %s is unset", OPERATOR_TOKEN_ENV)
        return None
    app = build_private_door(
        routes=private_routes(deps),
        metrics=deps.metrics,
        token=token,
    )
    try:
        runner = await serve(app, port, host=PRIVATE_API_HOST)
    except OSError as exc:
        log.error("private api door not opened on port %s: %s", port, exc.strerror)
        return None
    bound_port = runner.addresses[0][1] if runner.addresses else port
    log.info("private api door listening on %s:%s", PRIVATE_API_HOST, bound_port)
    return runner
