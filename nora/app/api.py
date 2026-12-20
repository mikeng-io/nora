"""Composition root for Nora's private and public v1 API doors."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import Any

from aiohttp import web

from nora.domain.api import Caller, CallerKind
from nora.domain.managed_ports import BindingStore
from nora.obs.health import serve
from nora.obs.health_api import health_route
from nora.obs.metrics import Metrics
from nora.obs.tracing import current_trace_id, instrument_aiohttp_app
from nora.people import (
    OPERATOR_TOKEN_ENV,
    SessionAuthority,
    identify_operator,
    identify_person,
    sessions_route,
)
from nora.web.v1 import CollectionRoute, build_door

log = logging.getLogger("nora.app.api")

PRIVATE_API_HOST = "127.0.0.1"
PRIVATE_API_PORT = 9110
PRIVATE_API_BASE_URL = f"http://{PRIVATE_API_HOST}:{PRIVATE_API_PORT}"


def _make_recorder(metrics: Metrics) -> Callable[[str, str, str], None]:
    def _record(contract: str, collection: str, outcome: str) -> None:
        metrics.inc(
            "nora_api_reads_total",
            contract=contract,
            collection=collection,
            outcome=outcome,
        )

    return _record


def build_private_door(
    *,
    routes: Sequence[CollectionRoute[Any]],
    metrics: Metrics,
    token: str,
) -> web.Application:
    """Build the instrumented private door over the routes it is given."""

    def _identify(authorization: str | None) -> Caller | None:
        return identify_operator(authorization, token=token)

    app = build_door(
        routes=routes,
        identify=_identify,
        record=_make_recorder(metrics),
        trace_id=current_trace_id,
    )
    instrument_aiohttp_app(app)
    return app


def build_public_door(
    *,
    routes: Sequence[CollectionRoute[Any]],
    metrics: Metrics,
    bindings: BindingStore,
    sessions: SessionAuthority,
) -> web.Application:
    """Build the instrumented public door; accepts a person's session and person routes only."""
    for route in routes:
        if CallerKind.PERSON not in route.callers:
            raise ValueError(
                f"public door serves only person routes; refusing {route.stable_name!r}"
            )

    async def _identify(authorization: str | None) -> Caller | None:
        return await identify_person(
            authorization,
            bindings=bindings,
            sessions=sessions,
        )

    app = build_door(
        routes=routes,
        identify=_identify,
        record=_make_recorder(metrics),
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


def public_routes(
    *, bindings: BindingStore, sessions: SessionAuthority,
) -> tuple[CollectionRoute[Any], ...]:
    """Every route the public door serves, gathered from its owners."""
    return (sessions_route(bindings=bindings, sessions=sessions),)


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
