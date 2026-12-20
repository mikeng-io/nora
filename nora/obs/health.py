"""GET /health and GET /metrics (spec C.9)."""

from __future__ import annotations

import importlib.metadata
import os
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from aiohttp import web


def config_staleness(paths: dict[str, str | Path], started_at: float) -> dict:
    """Changed bind-mounted files require container recreation because a restart can retain the old
    inode. Unreadable files report disk_mtime=None and stale=False."""
    out: dict[str, dict] = {}
    for name, path in paths.items():
        try:
            mtime = os.path.getmtime(path)
            out[name] = {
                "disk_mtime": datetime.fromtimestamp(mtime, UTC).isoformat(),
                "stale": mtime > started_at,
            }
        except OSError:
            out[name] = {"disk_mtime": None, "stale": False}
    return out


class LLMState:
    """Tiny mutable holder the handler updates after a successful invocation."""

    def __init__(self) -> None:
        self.last_success_at: float | None = None


def _strands_version() -> str:
    return importlib.metadata.version("strands-agents")


def _sum_series(metrics, name: str) -> float:
    return sum(v for (n, _labels), v in metrics.snapshot().items() if n == name)


async def _account(registry, adapter) -> str | None:
    """Her account: the registered identity, else the memoized resolve."""
    if registry is not None:
        identity = registry.identities.get(adapter.platform)
        return identity.primary if identity is not None else None
    try:
        return (await adapter.resolve_identity()).primary
    except Exception:                      # noqa: BLE001 — a health check never raises
        return None


def _computer_block(computer_health) -> dict:
    """The scoped computer registry's state, reported, never counted toward `healthy`."""
    if computer_health is None:
        return {}
    try:
        return {"computer": computer_health()}
    except Exception:                          # noqa: BLE001 — a health check never raises
        return {"computer": {"state": "unavailable"}}


def build_health_app(
    *, adapter, store, doctrine_store, metrics, started_at: float,
    llm_state: LLMState,
    adapters=None,
    registry=None,
    identity_file: str | Path | None = None, policy_file: str | Path | None = None,
    config_reload=None, computer_health=None,
    clock: Callable[[], float] = time.time,
) -> web.Application:
    app = web.Application()
    # Trace application requests while excluding routine health and metrics polls.
    from nora.obs.tracing import instrument_aiohttp_app
    instrument_aiohttp_app(app)
    app["adapter"] = adapter
    # `adapter` stays Signal's because `sse` is a pinned contract; the per-platform map keeps a
    # wedged second platform from leaving /health at 200. An empty map means no platforms; None
    # falls back to `adapter`.
    if adapters is not None:
        app["adapters"] = dict(adapters)
    else:
        app["adapters"] = {adapter.platform: adapter} if adapter is not None else {}
    app.update(
        store=store, doctrine_store=doctrine_store, metrics=metrics,
        config_reload=config_reload, started_at=started_at, llm_state=llm_state,
        computer_health=computer_health)
    # The bind-mounted, load-once config files — for the staleness canary below.
    app["config_files"] = {
        name: path for name, path in
        (("identity", identity_file), ("policy", policy_file)) if path is not None
    }

    async def health(request: web.Request) -> web.Response:
        a = request.app
        healthy = True

        try:
            adapter_health = await a["adapter"].health()
            sse = {
                "connected": adapter_health.connected,
                "last_event_age_seconds": adapter_health.last_event_age_seconds,
                "platform": adapter_health.platform,
            }
            # Resolve account identity independently because adapter health describes connectivity.
            sse_degraded = adapter_health.degraded
            sse["account"] = await _account(registry, a["adapter"])
        except Exception:                      # noqa: BLE001 — a health check never raises
            sse = {"connected": False}
            sse_degraded = False
        if not sse.get("connected", False) and not sse_degraded:
            healthy = False

        # Treat unreadable platforms as disconnected so health cannot silently omit them.
        platforms = {}
        for name, plat_adapter in a["adapters"].items():
            try:
                plat_health = await plat_adapter.health()
                entry = {
                    "connected": plat_health.connected,
                    "last_event_age_seconds": plat_health.last_event_age_seconds,
                    # A degraded adapter is registered, answers no sends and emits no events;
                    # without this field it is indistinguishable from a quiet room.
                    "degraded": plat_health.degraded,
                    "detail": plat_health.detail,
                }
                entry["account"] = await _account(registry, plat_adapter)
            except Exception:                  # noqa: BLE001 — a health check never raises
                entry = {"connected": False, "last_event_age_seconds": None, "account": None,
                         "degraded": False, "detail": ""}
            if registry is not None:
                entry["state"] = registry.state_of(name)
            # A DEGRADED platform does not make Nora unhealthy: a 503 would
            # fail the container healthcheck and take the other platforms down
            # with it. It is reported in the entry instead.
            if not entry["connected"] and not entry.get("degraded"):
                healthy = False
            platforms[name] = entry
        if registry is not None and registry.adapters and not registry.live_platforms():
            healthy = False

        try:
            stats = await a["store"].stats()
            store = {"reachable": True, "rows": stats["messages"]}
        except Exception:                      # noqa: BLE001
            store = {"reachable": False}
            healthy = False

        try:
            doctrine_sha256 = a["doctrine_store"].get().sha256
        except Exception:                      # noqa: BLE001
            doctrine_sha256 = None
            healthy = False

        body = {
            "sse": sse,
            "platforms": platforms,
            "store": store,
            "omniroute": {"last_success_at": a["llm_state"].last_success_at},
            "errors_since_restart": _sum_series(a["metrics"], "nora_errors_total"),
            "uptime_seconds": clock() - a["started_at"],
            "doctrine_sha256": doctrine_sha256,
            "strands_version": _strands_version(),
        }
        body.update(_computer_block(a["computer_health"]))
        # Atomic edits replace the mounted inode, so recreate the container to pick up the new file.
        if a["config_files"]:
            body["config"] = config_staleness(a["config_files"], a["started_at"])
            if a["config_reload"] is not None:
                for name, state in a["config_reload"]().items():
                    body["config"].setdefault(name, {}).update(state)
        return web.json_response(body, status=200 if healthy else 503)

    async def metrics_endpoint(request: web.Request) -> web.Response:
        # Deliberately not prometheus-client's own CONTENT_TYPE_LATEST: it
        # advertises "version=1.0.0" even though generate_latest() renders the
        # classic 0.0.4-style text format.
        text = request.app["metrics"].render()
        return web.Response(text=text, headers={"Content-Type": "text/plain; version=0.0.4"})

    app.router.add_get("/health", health)
    app.router.add_get("/metrics", metrics_endpoint)
    return app


async def serve(app: web.Application, port: int) -> web.AppRunner:
    # Disable access logs to avoid a line per health check and scrape.
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    # health/metrics must be reachable from outside the container.
    site = web.TCPSite(runner, "0.0.0.0", port)  # noqa: S104
    await site.start()
    return runner
