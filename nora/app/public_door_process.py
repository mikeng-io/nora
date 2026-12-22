"""The public API door as a process of its own: `nora public-door`.

It loads configuration, policy and doctrine, opens one engine with a small pool and a statement
limit, builds the door's parts and serves them. It runs no migration. It answers liveness and
readiness at its root without a caller; while it is not ready every other request is unavailable.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import sqlalchemy as sa
from aiohttp import web
from aiohttp.typedefs import Middleware

from nora.app.public_door import DoorParts, PublicDoorError, open_door_parts, public_door
from nora.config import ConfigError, load
from nora.config_reload import ReloadFiles
from nora.domain.managed import OutcomeStatus, Verdict
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.migrations_runner import head_revision
from nora.obs.health import serve
from nora.obs.metrics import Metrics
from nora.persons import PersonsError
from nora.policy import PolicyError
from nora.web.v1.responses import unavailable_auth

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

    from nora.config import Config
    from nora.config_api import PublicDoorConfig

log = logging.getLogger("nora.app.public_door_process")

LIVE_PATH = "/live"
READY_PATH = "/ready"
#: How often readiness is asked again, so a dependency that returns is served within 5 s.
READINESS_SECONDS = 5.0
_MANAGED_URLS = ("kratos_admin_url", "kratos_public_url", "keto_read_url", "keto_write_url")

Probe = Callable[[], Awaitable[bool]]


class PublicDoorStartupError(Exception):
    """The door will not start with this configuration; the message names the setting."""


def door_settings(cfg: Config) -> tuple[PublicDoorConfig, str]:
    """The `[api.public]` settings and the database URL, or a refusal naming what is missing."""
    door = cfg.api.public
    if not door.enabled:
        raise PublicDoorStartupError("[api.public] enabled is false")
    if cfg.identity.backend != "managed":
        raise PublicDoorStartupError('[identity] backend must be "managed"')
    if not door.portal_origin:
        raise PublicDoorStartupError("[api.public] portal_origin is unset")
    for name in _MANAGED_URLS:
        if not getattr(cfg.identity.managed, name):
            raise PublicDoorStartupError(f"[identity.managed] {name} is unset")
    database_url = cfg.credentials.get(cfg.store.database_url_env, "")
    if not database_url:
        raise PublicDoorStartupError("the variable [store] database_url_env names is unset")
    return door, database_url


class Readiness:
    """Whether the door may answer: every probe passes and the boot reads are done. Asked again
    on an interval; a dependency that fails makes it not ready until it answers again."""

    def __init__(
        self, probes: dict[str, Probe], *, boot: Callable[[], Awaitable[object]],
        timeout: float,
    ) -> None:
        self._probes, self._boot, self._timeout = probes, boot, timeout
        self._booted = False
        self.ready = False
        self._failing: tuple[str, ...] = ()

    async def check(self) -> bool:
        """Ask every probe at once, then the boot reads once they pass; publish the answer."""
        names = tuple(self._probes)
        answers = await asyncio.gather(*(self._ask(self._probes[name]) for name in names))
        failing = tuple(name for name, ok in zip(names, answers, strict=True) if not ok)
        if not failing and not self._booted:
            self._booted = await self._ask(self._booted_now)
            failing = () if self._booted else ("boot reads",)
        if failing != self._failing:
            if failing:
                log.warning("public door not ready: %s unavailable", ", ".join(failing))
            else:
                log.info("public door ready")
        self._failing, self.ready = failing, not failing
        return self.ready

    async def _booted_now(self) -> bool:
        await self._boot()
        return True

    async def _ask(self, probe: Probe) -> bool:
        try:
            async with asyncio.timeout(self._timeout):
                return await probe()
        except Exception:  # noqa: BLE001 — any failure is not ready; its detail may name a host
            return False

    async def run(self, interval: float = READINESS_SECONDS) -> None:
        while True:
            await asyncio.sleep(interval)
            await self.check()


def health_gate(readiness: Readiness) -> Middleware:
    """A middleware, placed before the door's, that answers liveness and readiness to anyone,
    naming nothing, and answers every other request unavailable while the door is not ready."""

    @web.middleware
    async def _gate(
        request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
    ) -> web.StreamResponse:
        if request.method == "GET" and request.path == LIVE_PATH:
            return web.json_response({"live": True})
        if request.method == "GET" and request.path == READY_PATH:
            return web.json_response({"ready": readiness.ready},
                                     status=200 if readiness.ready else 503)
        if not readiness.ready:
            return unavailable_auth(no_store=True)
        return await handler(request)

    return _gate


def _probes(parts: DoorParts, engine: AsyncEngine, head: str) -> dict[str, Probe]:
    managed = parts.shared.managed

    async def _schema() -> bool:
        async with engine.connect() as conn:
            found = (await conn.execute(sa.text("SELECT version_num FROM alembic_version"))).all()
        return [row[0] for row in found] == [head]

    async def _kratos_admin() -> bool:
        state = await managed.registry.identity_state(external_id="readiness-probe")
        return state.verdict is not Verdict.UNAVAILABLE

    async def _kratos_public() -> bool:
        outcome, _session = await parts.kratos_public.whoami("readiness-probe")
        return outcome.status is not OutcomeStatus.UNAVAILABLE

    return {"database": _schema, "kratos admin": _kratos_admin,
            "kratos public": _kratos_public, "keto": managed.grants_reachable}


@dataclass
class _Running:
    engine: AsyncEngine
    parts: DoorParts
    runner: web.AppRunner


class PublicDoorProcess:
    """One public door: `start` opens it, `run` keeps it and its reloads going, `shutdown` closes
    its streams first, then its parts, then its pool."""

    def __init__(self, cfg: Config) -> None:
        self.settings, self._database_url = door_settings(cfg)
        self.cfg = cfg
        self.readiness: Readiness | None = None
        self.reload: ReloadFiles | None = None
        self._running: _Running | None = None
        self._tasks: tuple[asyncio.Task[None], ...] = ()

    @property
    def parts(self) -> DoorParts:
        if self._running is None:
            raise RuntimeError("the public door is not started")
        return self._running.parts

    @property
    def port(self) -> int:
        if self._running is None or not self._running.runner.addresses:
            raise RuntimeError("the public door is not listening")
        return int(self._running.runner.addresses[0][1])

    async def start(self) -> None:
        """Open the door; a dependency that is down leaves it listening and not ready."""
        cfg, door = self.cfg, self.settings
        try:
            self.reload = ReloadFiles(policy_path=cfg.policy_file, identity_path=cfg.identity_file,
                                      ai_peer=cfg.agent.name, metrics=Metrics(), strict_boot=True)
        except (PolicyError, PersonsError, ValueError) as exc:
            raise PublicDoorStartupError(f"policy or identity file refused ({type(exc).__name__})"
                                    ) from None
        engine = create_sql_engine(
            self._database_url, pool_size=door.pool_size,
            pool_timeout=door.statement_timeout_seconds,
            session_settings={
                "statement_timeout": str(int(door.statement_timeout_seconds * 1000)),
                "application_name": "nora_public_door",
            },
        )
        try:
            parts = await open_door_parts(cfg, engine, policy=self.reload.policy,
                                          database_url=self._database_url)
        except PublicDoorError as exc:
            await engine.dispose()
            raise PublicDoorStartupError(str(exc)) from None
        except BaseException:
            await engine.dispose()
            raise
        try:
            self.readiness = Readiness(
                _probes(parts, engine, head_revision()),
                boot=lambda: parts.shared.managed.access.refresh_aliases(ttl_seconds=0),
                timeout=cfg.identity.managed.timeout_seconds,
            )
            try:
                app = public_door(parts)
            except ValueError as exc:
                raise PublicDoorStartupError(f"[api.public] portal_origin: {exc}") from None
            app.middlewares.insert(0, health_gate(self.readiness))
            await self.readiness.check()
            runner = await serve(app, door.port, host=door.host)
        except BaseException:
            await parts.aclose()
            await engine.dispose()
            raise
        self._running = _Running(engine=engine, parts=parts, runner=runner)
        log.info("public door listening on port %s", self.port)

    async def run(self) -> None:
        """Start, then reload policy and identity and ask readiness again until cancelled."""
        await self.start()
        if self.reload is None or self.readiness is None:
            raise RuntimeError("the public door did not start")
        loop = asyncio.get_running_loop()
        self._tasks = (loop.create_task(self.reload.run()), loop.create_task(self.readiness.run()))
        await asyncio.gather(*self._tasks)

    async def shutdown(self) -> None:
        """Close the streams with the listener, then what the parts built, then the pool."""
        tasks, self._tasks = self._tasks, ()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        running, self._running = self._running, None
        if running is None:
            return
        await running.runner.cleanup()
        await running.parts.aclose()
        await running.engine.dispose()
        log.info("public door stopped")


def public_door_process(config_path: Path) -> PublicDoorProcess:
    """The process for `config_path`, refused before anything opens when the door is off or
    its settings are incomplete."""
    try:
        cfg = load(config_path, require_secrets=False)
    except ConfigError as exc:
        raise PublicDoorStartupError(str(exc)) from None
    return PublicDoorProcess(cfg)
