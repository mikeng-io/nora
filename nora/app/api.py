"""Composition root for Nora's private v1 API door."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from aiohttp import web

from nora.domain.api import Caller
from nora.obs.health import serve
from nora.obs.health_api import health_route
from nora.obs.metrics import Metrics
from nora.obs.tracing import current_trace_id, instrument_aiohttp_app
from nora.people import OPERATOR_TOKEN_ENV, identify_operator, operator_token
from nora.web.v1 import CollectionRoute, build_door

log = logging.getLogger("nora.app.api")

PRIVATE_API_HOST = "127.0.0.1"
PRIVATE_API_PORT = 9110
PRIVATE_API_BASE_URL = f"http://{PRIVATE_API_HOST}:{PRIVATE_API_PORT}"


def build_private_door(
    *,
    adapters: Mapping[str, Any],
    store: Any,
    doctrine_store: Any,
    metrics: Metrics,
    registry: Any = None,
    secret_path: Path = Path("secret.toml"),
    environ: Mapping[str, str] | None = None,
    clock: Callable[[], float] = time.time,
    extra_routes: tuple[CollectionRoute[Any], ...] = (),
) -> web.Application:
    """Gather declared v1 routes and build the instrumented private API application."""
    routes: list[CollectionRoute[Any]] = [
        health_route(
            adapters=adapters,
            registry=registry,
            store=store,
            doctrine_store=doctrine_store,
            clock=clock,
        ),
        *extra_routes,
    ]

    def _identify(authorization: str | None) -> Caller | None:
        return identify_operator(
            authorization,
            secret_path=secret_path,
            environ=environ,
        )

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


async def open_private_door(
    deps: Any,
    *,
    host: str = PRIVATE_API_HOST,
    port: int = PRIVATE_API_PORT,
    secret_path: Path = Path("secret.toml"),
    environ: Mapping[str, str] | None = None,
) -> web.AppRunner | None:
    """Open the loopback private API door when the operator token is set, else stay closed."""
    if not operator_token(secret_path, environ):
        log.info("private api door not opened: %s is unset", OPERATOR_TOKEN_ENV)
        return None
    app = build_private_door(
        adapters=deps.registry.adapters,
        registry=deps.registry,
        store=deps.audit,
        doctrine_store=deps.doctrine_store,
        metrics=deps.metrics,
        secret_path=secret_path,
        environ=environ,
    )
    runner = await serve(app, port, host=host)
    bound_port = runner.addresses[0][1] if runner.addresses else port
    log.info("private api door listening on %s:%s", host, bound_port)
    return runner
