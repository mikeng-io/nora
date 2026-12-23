"""GET /health, GET /metrics, and shared installation health measurement."""

from __future__ import annotations

import importlib.metadata
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from aiohttp import web


class PartState(StrEnum):
    """Health state of one measured installation part."""

    OK = "ok"
    DEGRADED = "degraded"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class PlatformMeasurement:
    """Measured health of one configured platform adapter."""

    name: str
    platform: str
    connected: bool
    degraded: bool
    last_event_age_seconds: float | None
    detail: str
    account: str | None
    registry_state: str | None
    health_ok: bool
    set_aside: int | None = None
    set_aside_oldest_seconds: float | None = None

    @property
    def part_state(self) -> PartState:
        """Map adapter measurements to the three-state part status."""
        if self.degraded or self.registry_state == "degraded":
            return PartState.DEGRADED
        if self.connected:
            return PartState.OK
        return PartState.UNAVAILABLE


@dataclass(frozen=True)
class StoreMeasurement:
    """Measured health of the record store."""

    reachable: bool
    rows: int | None = None

    @property
    def part_state(self) -> PartState:
        """Map store reachability to ok or unavailable."""
        return PartState.OK if self.reachable else PartState.UNAVAILABLE


@dataclass(frozen=True)
class DoctrineMeasurement:
    """Measured health of the loaded doctrine."""

    sha256: str | None

    @property
    def part_state(self) -> PartState:
        """Map doctrine readability to ok or unavailable."""
        return PartState.OK if self.sha256 is not None else PartState.UNAVAILABLE


@dataclass(frozen=True)
class HealthMeasurement:
    """Single observation of configured platforms, the record store and the doctrine."""

    observed_at: datetime
    platforms: tuple[PlatformMeasurement, ...]
    store: StoreMeasurement
    doctrine: DoctrineMeasurement
    primary: PlatformMeasurement | None = None
    all_platforms_degraded: bool = False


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


async def _measure_platform(
    name: str,
    plat_adapter: Any,
    *,
    registry: Any,
    include_account: bool,
) -> PlatformMeasurement:
    """Measure one platform adapter without letting failures escape."""
    registry_state = registry.state_of(name) if registry is not None else None
    try:
        plat_health = await plat_adapter.health()
        account = await _account(registry, plat_adapter) if include_account else None
        return PlatformMeasurement(
            name=name,
            platform=plat_health.platform,
            connected=bool(plat_health.connected),
            degraded=bool(plat_health.degraded),
            last_event_age_seconds=plat_health.last_event_age_seconds,
            detail=plat_health.detail,
            account=account,
            registry_state=registry_state,
            health_ok=True,
            set_aside=getattr(plat_health, "set_aside", None),
            set_aside_oldest_seconds=getattr(plat_health, "set_aside_oldest_seconds", None),
        )
    except Exception:                      # noqa: BLE001 — a health check never raises
        return PlatformMeasurement(
            name=name,
            platform=getattr(plat_adapter, "platform", name),
            connected=False,
            degraded=False,
            last_event_age_seconds=None,
            detail="",
            account=None,
            registry_state=registry_state,
            health_ok=False,
        )


async def measure_health(
    *,
    adapters: Mapping[str, Any],
    store: Any,
    doctrine_store: Any,
    adapter: Any = None,
    registry: Any = None,
    clock: Callable[[], float] = time.time,
    include_accounts: bool = True,
) -> HealthMeasurement:
    """Measure every configured platform, the record store and the doctrine once."""
    observed_at = datetime.fromtimestamp(clock(), tz=UTC)
    platforms: list[PlatformMeasurement] = []
    primary: PlatformMeasurement | None = None
    for name, plat_adapter in adapters.items():
        measured = await _measure_platform(
            name, plat_adapter, registry=registry, include_account=include_accounts,
        )
        platforms.append(measured)
        if adapter is not None and plat_adapter is adapter:
            primary = measured
    if adapter is not None and primary is None:
        primary = await _measure_platform(
            getattr(adapter, "platform", "primary"),
            adapter,
            registry=registry,
            include_account=include_accounts,
        )

    try:
        stats = await store.stats()
        store_measurement = StoreMeasurement(reachable=True, rows=stats["messages"])
    except Exception:                      # noqa: BLE001 — a health check never raises
        store_measurement = StoreMeasurement(reachable=False)

    try:
        doctrine_measurement = DoctrineMeasurement(sha256=doctrine_store.get().sha256)
    except Exception:                      # noqa: BLE001 — a health check never raises
        doctrine_measurement = DoctrineMeasurement(sha256=None)

    all_degraded = bool(
        registry is not None and registry.adapters and not registry.live_platforms(),
    )
    return HealthMeasurement(
        observed_at=observed_at,
        platforms=tuple(platforms),
        store=store_measurement,
        doctrine=doctrine_measurement,
        primary=primary,
        all_platforms_degraded=all_degraded,
    )


def _computer_block(computer_health) -> dict:
    """The scoped computer registry's state, reported, never counted toward `healthy`."""
    if computer_health is None:
        return {}
    try:
        return {"computer": computer_health()}
    except Exception:                          # noqa: BLE001 — a health check never raises
        return {"computer": {"state": "unavailable"}}


async def _bridge_block(bridge_health) -> dict[str, dict[str, Any]]:
    """Whether what bridges hand her is worked on; a connected platform does not say so."""
    if bridge_health is None:
        return {}
    try:
        measured = await bridge_health()
        return {"bridge": {"ok": bool(measured["ok"]), "detail": measured["detail"]}}
    except Exception:                          # noqa: BLE001 — a health check never raises
        return {"bridge": {"ok": False, "detail": "unavailable"}}


def _sse_block(primary: PlatformMeasurement | None) -> tuple[dict[str, Any], bool]:
    """Project the primary adapter measurement onto /health's sse payload."""
    if primary is None or not primary.health_ok:
        return {"connected": False}, False
    return (
        {
            "connected": primary.connected,
            "last_event_age_seconds": primary.last_event_age_seconds,
            "platform": primary.platform,
            "account": primary.account,
        },
        primary.degraded,
    )


def _platform_entry(measured: PlatformMeasurement) -> dict[str, Any]:
    """Project one platform measurement onto /health's platforms payload."""
    entry: dict[str, Any] = {
        "connected": measured.connected,
        "last_event_age_seconds": measured.last_event_age_seconds,
        "degraded": measured.degraded,
        "detail": measured.detail,
        "account": measured.account,
    }
    if measured.registry_state is not None:
        entry["state"] = measured.registry_state
    return entry


def build_health_app(
    *, adapter, store, doctrine_store, metrics, started_at: float,
    llm_state: LLMState,
    adapters=None,
    registry=None,
    identity_file: str | Path | None = None, policy_file: str | Path | None = None,
    config_reload=None, computer_health=None, bridge_health=None,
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
        computer_health=computer_health, bridge_health=bridge_health)
    # The bind-mounted, load-once config files — for the staleness canary below.
    app["config_files"] = {
        name: path for name, path in
        (("identity", identity_file), ("policy", policy_file)) if path is not None
    }

    async def health(request: web.Request) -> web.Response:
        a = request.app
        measurement = await measure_health(
            adapter=a["adapter"],
            adapters=a["adapters"],
            registry=registry,
            store=a["store"],
            doctrine_store=a["doctrine_store"],
            clock=clock,
            include_accounts=True,
        )
        sse, sse_degraded = _sse_block(measurement.primary)
        healthy = sse.get("connected", False) or sse_degraded
        platforms: dict[str, dict[str, Any]] = {}
        for measured in measurement.platforms:
            platforms[measured.name] = _platform_entry(measured)
            if not measured.connected and not measured.degraded:
                healthy = False
        if measurement.all_platforms_degraded:
            healthy = False
        if measurement.store.reachable:
            store_body: dict[str, Any] = {"reachable": True, "rows": measurement.store.rows}
        else:
            store_body = {"reachable": False}
            healthy = False
        if measurement.doctrine.sha256 is None:
            healthy = False
        bridge = await _bridge_block(a["bridge_health"])
        if bridge and not bridge["bridge"]["ok"]:
            healthy = False

        body = {
            "sse": sse,
            "platforms": platforms,
            "store": store_body,
            "omniroute": {"last_success_at": a["llm_state"].last_success_at},
            "errors_since_restart": _sum_series(a["metrics"], "nora_errors_total"),
            "uptime_seconds": clock() - a["started_at"],
            "doctrine_sha256": measurement.doctrine.sha256,
            "strands_version": _strands_version(),
        }
        body.update(_computer_block(a["computer_health"]))
        body.update(bridge)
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


async def serve(
    app: web.Application,
    port: int,
    *,
    host: str = "0.0.0.0",  # noqa: S104 — health/metrics binds all interfaces unless overridden
) -> web.AppRunner:
    from nora.obs.bootstrap import spans_leave
    app.on_response_prepare.append(spans_leave)
    # Disable access logs to avoid a line per health check and scrape.
    runner = web.AppRunner(app, access_log=None)
    try:
        await runner.setup()
        await web.TCPSite(runner, host, port).start()
    except BaseException:
        # A start that fails or is cancelled midway leaves nothing open: when startup ran only in
        # part, the runner skips the shutdown hooks that undo it, so they run here.
        try:
            if runner.server is None:
                app.on_shutdown.freeze()
                await app.shutdown()
        finally:
            await runner.cleanup()
        raise
    return runner
