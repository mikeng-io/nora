"""Mount bridge reads on the health app behind the shared bearer because network neighbors cannot be
trusted. Report bounded queue and reader health with unmeasured sections unavailable so outages
cannot look like empty queues."""

from __future__ import annotations

import logging
from typing import Any

from aiohttp import web

from nora.infra.service_auth import service_auth_ok

log = logging.getLogger("nora.web.bridge")


def register_bridge_routes(app: web.Application, *, runtime: Any) -> None:
    """Accept only the composed bridge runtime to keep policy and the dependency graph out of web
    handlers."""

    async def bridge_queue(request: web.Request) -> web.Response:
        if not service_auth_ok(request.headers.get("Authorization")):
            return web.json_response({"error": "unauthorized"}, status=401)
        return web.json_response(await runtime.queue_snapshot())

    async def bridge_health(request: web.Request) -> web.Response:
        if not service_auth_ok(request.headers.get("Authorization")):
            return web.json_response({"error": "unauthorized"}, status=401)
        body = await runtime.health()
        return web.json_response(body, status=200 if body["ok"] else 503)

    app.router.add_get("/app/v1/bridge/queue", bridge_queue)
    app.router.add_get("/app/v1/bridge/health", bridge_health)
