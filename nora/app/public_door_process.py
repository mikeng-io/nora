"""The public API door as a process of its own: `nora public-door`.

It loads configuration, policy and doctrine, opens one engine with a small pool and a statement
limit, builds the door's parts and serves them. It runs no migration. It answers liveness and
readiness at its root without a caller; while it is not ready, every other request asks again first
and is unavailable when it still is not.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import gc
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from aiohttp import web
from aiohttp.typedefs import Middleware

from nora.app.audit_log import AuditLogRecord, start_audit_log
from nora.app.public_door import (
    DoorParts,
    PublicDoorError,
    close_each,
    open_door_parts,
    public_door,
)
from nora.app.runtime import BackgroundTasks
from nora.app.stopping import run_until_stopped
from nora.config import ConfigError, load
from nora.config.reload import POLL_SECONDS, ReloadFiles
from nora.domain.managed import OutcomeStatus
from nora.domain.resource_registry import DiscoveredRooms
from nora.domain.zone import live_in
from nora.infra.sql.engine import DatabaseRefusedError, create_sql_engine, database_address
from nora.infra.sql.migrations_runner import head_revision, refuse_schema_behind
from nora.infra.sql.resource_registry import StoredChannelDirectory
from nora.infra.sql.work_nudges import send_after_commit
from nora.infra.version import VersionManifest
from nora.infra.work_queue import work_queue
from nora.obs import bootstrap
from nora.obs.health import serve
from nora.obs.logging import setup_logging
from nora.obs.metrics import Metrics
from nora.persons import PersonsError
from nora.policy import PolicyError
from nora.web.v1.door import validate_portal_origin
from nora.web.v1.responses import unavailable_auth

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

    from nora.config import Config
    from nora.config.api import PublicDoorConfig

log = logging.getLogger("nora.app.public_door_process")

LIVE_PATH = "/live"
READY_PATH = "/ready"
#: How often readiness is asked again, so a dependency that returns is served within 5 s.
READINESS_SECONDS = 5.0
#: How long a stop waits for its loops to close what they hold before it interrupts them.
LOOP_CLOSE_SECONDS = 2.0
#: How many new objects Python lets come before it looks for those nobody holds any more. A page of
#: rows makes hundreds of thousands: at its own 700 the door spent a fifth of its time on looking.
FREES_AFTER = 50_000
_MANAGED_URLS = ("kratos_admin_url", "kratos_public_url")

Probe = Callable[[], Awaitable[bool]]


class PublicDoorStartupError(Exception):
    """The door will not start with this configuration; the message names the setting."""


def start_tracing(cfg: Config) -> None:
    """Send the door's spans where `[obs.tracing]` says, as the service `public-door`."""
    running = VersionManifest().current().entry
    bootstrap.start_tracing(
        cfg.obs.tracing, service_name="public-door",
        service_version=running.version if running is not None else "",
        environment=cfg.obs.errors.environment, credentials=cfg.credentials, strangers_call=True)


def door_settings(cfg: Config) -> tuple[PublicDoorConfig, str]:
    """The `[api.public]` settings and the database URL, or a refusal naming what is missing."""
    door = cfg.api.public
    if not door.enabled:
        raise PublicDoorStartupError("[api.public] enabled is false")
    if cfg.identity.backend != "managed":
        raise PublicDoorStartupError('[identity] backend must be "managed"')
    if not door.portal_origin:
        raise PublicDoorStartupError("[api.public] portal_origin is unset")
    try:
        validate_portal_origin(door.portal_origin)
    except ValueError as exc:
        raise PublicDoorStartupError(f"[api.public] portal_origin: {exc}") from None
    for name in _MANAGED_URLS:
        if not getattr(cfg.identity.managed, name):
            raise PublicDoorStartupError(f"[identity.managed] {name} is unset")
    if bool(door.url) != bool(cfg.identity.managed.hydra_admin_url):
        raise PublicDoorStartupError(
            "[api.public] url and [identity.managed] hydra_admin_url go together")
    database_url = cfg.credentials.get(cfg.store.database_url_env, "")
    if not database_url:
        raise PublicDoorStartupError("the variable [store] database_url_env names is unset")
    try:
        database_address(database_url)
    except DatabaseRefusedError as exc:
        raise PublicDoorStartupError(str(exc)) from None
    return door, database_url


class Readiness:
    """Whether the door may answer: every probe passes and the boot reads are done. Asked again
    on an interval, and by a request that finds it not ready: where the process is frozen between
    requests, the interval alone may never finish a round, and a round that was frozen fails."""

    def __init__(
        self, probes: dict[str, Probe], *, boot: Callable[[], Awaitable[object]],
        timeout: float,
    ) -> None:
        self._probes, self._boot, self._timeout = probes, boot, timeout
        self._booted = False
        self.ready = False
        self._failing: tuple[str, ...] = ()
        self._asking, self._begun, self._ending = asyncio.Lock(), 0, False

    async def check(self) -> bool:
        """Ask in a round of its own, once the one that runs has ended."""
        async with self._asking:
            return await self._round()

    async def recheck(self) -> bool:
        """The answer of a round begun after this call, which all who wait for one share."""
        before = self._begun
        async with self._asking:
            if self._begun > before or self._ending:
                return self.ready
            return await self._round()

    async def _round(self) -> bool:
        """Ask every probe at once, then the boot reads once they pass; publish the answer."""
        self._begun += 1
        names = tuple(self._probes)
        asked = [asyncio.ensure_future(self._ask(self._probes[name])) for name in names]
        try:
            answers = await asyncio.gather(*asked)
        except asyncio.CancelledError:
            # The gather ends with the first question that stops; another may be closing its
            # connection still.
            await asyncio.wait(asked, timeout=LOOP_CLOSE_SECONDS)
            raise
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
        try:
            while True:
                await asyncio.sleep(interval)
                await self.check()
        finally:
            self._ending = True  # a request that waits must not hold up the stop with a new round


def with_health(app: web.Application, readiness: Readiness) -> web.Application:
    """Put the health gate before `app`'s own middlewares; a route of `app` on either health
    path is refused, since the gate would answer it."""
    taken = {resource.canonical for resource in app.router.resources()}
    if taken & {LIVE_PATH, READY_PATH}:
        raise ValueError("a route may not be served on a health path")
    app.middlewares.insert(0, health_gate(readiness))
    return app


def health_gate(readiness: Readiness) -> Middleware:
    """A middleware, placed before the door's, that answers liveness and readiness to anyone,
    naming nothing, and answers every other request unavailable while the door is not ready, which
    it asks again first."""

    @web.middleware
    async def _gate(
        request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
    ) -> web.StreamResponse:
        asked = request.method in ("GET", "HEAD")
        if asked and request.path == LIVE_PATH:
            return web.json_response({"live": True})
        if asked and request.path == READY_PATH:
            return web.json_response({"ready": readiness.ready},
                                     status=200 if readiness.ready else 503)
        if not readiness.ready and not await readiness.recheck():
            return unavailable_auth(no_store=True)
        return await handler(request)

    return _gate


def _probes(parts: DoorParts, probe_engine: AsyncEngine, head: str) -> dict[str, Probe]:
    """Readiness's questions; the database is asked on `probe_engine`, never the requests' pool."""
    managed = parts.shared.managed
    usable = told = (head,)

    async def _schema() -> bool:
        nonlocal usable, told
        async with probe_engine.connect() as conn:
            found = (await conn.execute(sa.text("SELECT version_num FROM alembic_version"))).all()
        tips = tuple(row[0] for row in found)
        if tips != usable:  # judged once: it reads the migration files, and warns of a newer one
            try:
                refuse_schema_behind(tips)
            except DatabaseRefusedError as exc:
                if tips != told:  # once for each schema found, however often the door asks
                    log.warning("public door: %s", exc)
                told = tips
                raise
            usable = tips
        return True

    async def _kratos_public() -> bool:
        outcome, _session = await parts.kratos_public.whoami("readiness-probe")
        return outcome.status is not OutcomeStatus.UNAVAILABLE

    return {"database": _schema, "kratos admin": managed.registry.reachable,
            "kratos public": _kratos_public}


@dataclass
class _Running:
    engine: AsyncEngine
    probe_engine: AsyncEngine
    parts: DoorParts
    runner: web.AppRunner
    audit_log: AuditLogRecord

    def closes(self) -> tuple[Callable[[], Awaitable[None]], ...]:
        """Streams with the listener, then what the parts built, then what is still to be entered in
        the audit log, then the pool, then readiness's."""
        return (self.runner.cleanup, self.parts.aclose, self.audit_log.close, self.engine.dispose,
                self.probe_engine.dispose)


class PublicDoorProcess:
    """One public door: `start` opens it, `run` keeps it and its reloads going, `shutdown` closes
    its streams first, then its parts, then its pool."""

    def __init__(
        self, cfg: Config, *, readiness_seconds: float = READINESS_SECONDS,
        reload_seconds: float = POLL_SECONDS, listen: dict[str, Any] | None = None,
    ) -> None:
        self.settings, self._database_url = door_settings(cfg)
        if listen:
            self.settings = self.settings.model_copy(update=listen)
        self.cfg = cfg
        self._readiness_seconds, self._reload_seconds = readiness_seconds, reload_seconds
        self.readiness: Readiness | None = None
        self.reload: ReloadFiles | None = None
        self._channels: StoredChannelDirectory | None = None
        self._running: _Running | None = None
        self._tasks: tuple[asyncio.Task[None], ...] = ()

    @property
    def parts(self) -> DoorParts:
        if self._running is None:
            raise RuntimeError("the public door is not started")
        return self._running.parts

    @property
    def listening(self) -> bool:
        return self._running is not None

    @property
    def port(self) -> int:
        if self._running is None or not self._running.runner.addresses:
            raise RuntimeError("the public door is not listening")
        return int(self._running.runner.addresses[0][1])

    async def start(self) -> None:
        """Open the door; a dependency that is down leaves it listening and not ready."""
        cfg, door = self.cfg, self.settings
        timeout = cfg.identity.managed.timeout_seconds
        engine = create_sql_engine(
            self._database_url, pool_size=door.pool_size,
            keep_connections=cfg.store.keep_connections,
            pool_timeout=door.statement_timeout_seconds,
            session_settings={
                "statement_timeout": str(int(door.statement_timeout_seconds * 1000)),
                "application_name": "nora_public_door",
            },
        )
        probe_engine = create_sql_engine(
            self._database_url, pool_size=1, pool_timeout=timeout,
            keep_connections=cfg.store.keep_connections,
            session_settings={"statement_timeout": str(int(timeout * 1000)),
                              "application_name": "nora_public_door_ready"},
        )
        engines = (engine.dispose, probe_engine.dispose)
        if (queue := work_queue(cfg.work_queue)) is not None:
            send_after_commit(engine, queue)
        try:
            self.reload = self._load_files(engine)
            parts = await open_door_parts(cfg, engine, policy=self.reload.policy,
                                          database_url=self._database_url)
        except BaseException as exc:
            with contextlib.suppress(Exception):
                await close_each(engines)
            if isinstance(exc, PublicDoorError):
                raise PublicDoorStartupError(str(exc)) from None
            raise
        try:
            self.readiness = Readiness(
                _probes(parts, probe_engine, head_revision()),
                boot=lambda: self._boot_reads(parts),
                timeout=timeout,
            )
            app = with_health(public_door(parts), self.readiness)
            # Before the listener, whose requests keep what is set here.
            audit_log = start_audit_log(engine, parts.shared.metrics, BackgroundTasks().spawn,
                                        service="public-door")
            await self.readiness.check()
            try:
                runner = await serve(app, door.port, host=door.host)
            except OSError as exc:
                raise PublicDoorStartupError(
                    f"[api.public] host and port: cannot listen ({exc.strerror})") from None
        except BaseException:
            with contextlib.suppress(Exception):
                await close_each((parts.aclose, *engines))
            raise
        self._running = _Running(engine=engine, probe_engine=probe_engine, parts=parts,
                                 runner=runner, audit_log=audit_log)
        log.info("public door listening on port %s", self.port)

    def _load_files(self, engine: AsyncEngine) -> ReloadFiles:
        """Policy and identity, whose Discord rooms are those the running Nora stored."""
        cfg, rooms = self.cfg, DiscoveredRooms(live_only=True)
        self._channels = StoredChannelDirectory(engine, rooms)
        try:
            return ReloadFiles(policy_path=cfg.policy_file, identity_path=cfg.identity_file,
                               ai_peer=cfg.agent.name, metrics=Metrics(), strict_boot=True,
                               policy_channels=self._channels, discovered_rooms=rooms)
        except (PolicyError, PersonsError, ValueError) as exc:
            raise PublicDoorStartupError(f"policy or identity file refused ({type(exc).__name__})"
                                         ) from None

    async def _boot_reads(self, parts: DoorParts) -> None:
        await parts.shared.managed.access.refresh_aliases(ttl_seconds=0)
        await self.refresh_rooms()
        await parts.room_names.refresh()

    async def refresh_rooms(self) -> None:
        """Read again which rooms the policy's Discord servers have."""
        if self._channels is not None and self.reload is not None:
            await self._channels.refresh(
                {guild_id for _, guild_id, _ in self.reload.policy.registry.spaces()})

    async def run(self) -> None:
        """Start, then reload policy and identity, ask readiness again and keep the accounts that
        sign people in, until cancelled."""
        await self.start()
        if self.reload is None or self.readiness is None:
            raise RuntimeError("the public door did not start")
        loop = asyncio.get_running_loop()
        self._tasks = (loop.create_task(self._reloading(self.reload)),
                       loop.create_task(self.readiness.run(self._readiness_seconds)),
                       loop.create_task(self.parts.providers.run()))
        await asyncio.gather(*self._tasks)

    async def _reloading(self, reload: ReloadFiles) -> None:
        while True:
            await asyncio.sleep(self._reload_seconds)
            await reload.apoll()
            # After the policy, so a server it has just named is read in the same round.
            await self.refresh_rooms()
            if self._running is not None:
                await self._running.parts.room_names.refresh()

    async def shutdown(self) -> None:
        """Close the streams with the listener, then what the parts built, then the pool."""
        tasks, self._tasks = self._tasks, ()
        for task in tasks:
            # A second cancel would interrupt a connection that is being closed for the first.
            if not task.cancelling():
                task.cancel()
        if tasks:
            _, late = await asyncio.wait(tasks, timeout=LOOP_CLOSE_SECONDS)
            for task in late:
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        running, self._running = self._running, None
        if running is None:
            return
        try:
            await close_each(running.closes())
        finally:
            log.info("public door stopped")


def public_door_process(
    config_path: Path, listen: dict[str, Any] | None = None, *, reads_settings: bool = True,
) -> PublicDoorProcess:
    """The process for `config_path`, refused before anything opens when the door is off or its
    settings are incomplete. `listen` holds the `host` and `port` to take instead of the file's.
    Without `reads_settings` it is good for that check alone, where there is no database."""
    try:
        cfg = load(config_path, require_secrets=False, reads_settings=reads_settings)
    except ConfigError as exc:
        raise PublicDoorStartupError(str(exc)) from None
    if reads_settings:
        live_in(cfg.cognition.timezone)
    return PublicDoorProcess(cfg, listen=listen)


async def serve_door(config_path: Path, listen: dict[str, Any] | None = None) -> int:
    """Serve the public door until a stop signal; refused, it opens no port and answers 1."""
    setup_logging(service="public-door", level="INFO", format="json", secrets=[])
    try:
        process = public_door_process(config_path, listen)
        logging_cfg = process.cfg.obs.logging
        setup_logging(service="public-door", level=logging_cfg.level, format=logging_cfg.format,
                      secrets=process.cfg.redaction_values())
        start_tracing(process.cfg)
        gc.set_threshold(FREES_AFTER, *gc.get_threshold()[1:])
        await run_until_stopped(process)
    except PublicDoorStartupError as exc:
        log.error("public door not started: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    # `nora public-door` without the rest of Nora, whose own command loads all of her.
    parser = argparse.ArgumentParser(prog="python -m nora.app.public_door_process")
    parser.add_argument("--config", default="config.toml")
    # In a container it must listen on the container's network, whatever the file says.
    parser.add_argument("--host", default=argparse.SUPPRESS)
    parser.add_argument("--port", type=int, default=argparse.SUPPRESS)
    given = vars(parser.parse_args())
    raise SystemExit(asyncio.run(serve_door(Path(given.pop("config")), given)))
