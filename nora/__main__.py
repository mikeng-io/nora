"""Load config before build_dependencies runs ordered startup validation."""

from __future__ import annotations

import argparse
import asyncio
import functools
import logging
import signal
import sys
import time
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from aiohttp.web import AppRunner

from . import config
from .agent.bedrock_models import ModelChoiceError
from .app import adoption, cli, lifecycle, runtime
from .app.api import open_private_door
from .app.composition import Dependencies, build_dependencies
from .app.link_notices import notice_sender
from .app.management import mount_management
from .app.revisions import RevisionRecorder
from .app.service_credentials import service_directory
from .app.source_health import SAMPLE_SECONDS, record_messages_forever, record_model_forever
from .app.startup import StartupError as StartupError
from .app.telegram_inside import TelegramInside
from .app.work_door import PORT as WORK_DOOR_PORT
from .app.work_door import WorkDoorProcess
from .app.work_upkeep import keeps_horizons
from .config import Config, ConfigError
from .infra.queue_message import unwrapped
from .obs.bootstrap import start_tracing
from .obs.errors import setup_errors
from .obs.health import build_health_app, serve
from .obs.logging import heartbeat, setup_logging
from .people import OPERATOR_TOKEN_ENV
from .skills.loader import skill_variants_for
from .web.api import register_web_routes
from .web.bridge import register_bridge_routes
from .web.otp import register_otp_routes
from .web.v1.services import Services
from .web.voice import register_voice

PRUNE_INTERVAL_SECONDS = 300.0
DEBOUNCE_SWEEP_INTERVAL_SECONDS = 300.0
DEBOUNCE_SWEEP_TTL_SECONDS = 3600.0
# Match the 30 s scrape interval. An absent scope exercises authentication without reading data.
COMPUTER_PROBE_INTERVAL_SECONDS = 30.0
# How long a recorded code request waits for this process to make and send its code.
OTP_SEND_INTERVAL_SECONDS = 1.0
# How long what is owed to a link's holders waits for this process to send it.
LINK_NOTICE_INTERVAL_SECONDS = 5.0
ADOPTION_START_DELAY_SECONDS = adoption.DEFAULT_START_DELAY_SECONDS

log = logging.getLogger("nora.__main__")

__all__ = ["App", "StartupError", "build_app", "build_parser", "main", "run_until_stopped"]

#: The signals that stop the process gracefully. `docker stop` (and so a compose
#: recreate) sends SIGTERM; a terminal's Ctrl-C sends SIGINT.
STOP_SIGNALS: tuple[signal.Signals, ...] = (signal.SIGTERM, signal.SIGINT)


def _read_config(path: Path) -> bytes:
    return Path(path).expanduser().resolve().read_bytes()


async def build_app(
    config_path: Path, *, loops: bool = True,
    beside: Callable[[Config], Awaitable[None]] | None = None,
) -> App:
    """`beside` opens what composing Nora already asks for in this process."""
    try:  # one read: the bytes parsed are the bytes the boot revision records
        source = await asyncio.to_thread(_read_config, config_path)
        cfg = config.load(config_path, source=source, starting=True)
    except OSError as exc:
        raise StartupError(f"config file not readable: {config_path} ({exc.strerror})") from exc
    except ConfigError as exc:
        raise StartupError(str(exc)) from exc
    try:  # built once, before anything opens; `load` has already refused a bad recogniser
        services = service_directory(cfg)
    except ValueError as exc:
        raise StartupError(str(exc)) from exc

    setup_logging(
        level=cfg.obs.logging.level,
        format=cfg.obs.logging.format,
        secrets=cfg.redaction_values(),
    )
    # Install after logging because the reporter consumes log records, but before tracing to capture
    # startup failures. Report only a baked version.
    from .infra.version import VersionManifest

    _manifest_entry = VersionManifest().current().entry
    _release = _manifest_entry.version if _manifest_entry is not None else ""
    setup_errors(
        enabled=cfg.obs.errors.enabled,
        dsn_env=cfg.obs.errors.dsn_env, credentials=cfg.credentials,
        environment=cfg.obs.errors.environment,
        release=_release,
    )
    start_tracing(
        cfg.obs.tracing, service_name="nora", service_version=_release,
        environment=cfg.obs.errors.environment, credentials=cfg.credentials)

    if beside is not None:
        await beside(cfg)
    try:
        deps = await build_dependencies(cfg, boot_config=(config_path, source), loops=loops)
    except ModelChoiceError as exc:
        raise StartupError(str(exc)) from exc
    return App(cfg=cfg, deps=deps, config_path=config_path, services=services, driven=not loops)


class App:
    def __init__(self, *, cfg, deps: Dependencies, config_path: Path | None = None,
                 driven: bool = False, services: Services | None = None) -> None:
        self.cfg = cfg
        self.deps = deps
        # The private door's services; none unless `build_app` read them from the settings.
        self.services = services if services is not None else Services()
        self.config_path = config_path
        # A window driver (eval window, backfill) is the only scheduler: no wake or observe
        # loop, and no maintenance worker that writes on its own clock.
        self.driven = driven
        self._health_runner: AppRunner | None = None
        self._api_runner: AppRunner | None = None

    # Convenience accessors: tests and the health app read these directly
    # rather than reaching into `deps`.
    @property
    def adapter(self):
        return self.deps.adapter

    @property
    def account(self) -> str | None:
        """Her Signal account, or None while Signal is degraded."""
        return self.deps.account

    @property
    def doctrine(self):
        return self.deps.doctrine

    @property
    def store(self):
        return self.deps.audit

    @property
    def llm_state(self):
        return self.deps.llm_state

    def health_app(self, *, started_at: float):
        """The `/health` application `run` serves — one builder, so a test
        reads the same handler production does."""
        deps = self.deps
        return build_health_app(
            adapter=deps.adapter, adapters=deps.registry.adapters,
            registry=deps.registry,
            store=deps.audit,
            doctrine_store=deps.doctrine_store, metrics=deps.metrics,
            started_at=started_at, llm_state=deps.llm_state,
            identity_file=self.cfg.identity_file, policy_file=self.cfg.policy_file,
            config_reload=deps.config_reload.status,
            computer_health=self._computer_health(),
            bridge_health=deps.bridge_runtime.health if deps.bridge_runtime is not None else None,
        )

    def _computer_health(self):
        scoped = self.cfg.computer.scoped
        if not (self.cfg.computer.enabled and scoped.enabled):
            return None
        from nora.domain.computer_vms import FileScopeEndpoints

        return FileScopeEndpoints(scoped.registry).status

    def start_platform_recovery(self, *, sleep=asyncio.sleep):
        """Retry degraded platforms in the background so they can recover without a restart."""
        return self.deps.background.spawn(
            self.deps.registry.recover_forever(sleep=sleep))

    async def run(self) -> None:
        deps = self.deps
        # Shared with register_web_routes below so /health's uptime and /app/v1/status's uptime
        # never disagree about when this process started.
        started_at = time.time()
        health_app = self.health_app(started_at=started_at)
        register_web_routes(
            health_app, store=deps.audit,
            persons=deps.persons, started_at=started_at,
            presence=deps.presence, presence_circles=tuple(deps.presence_circles),
            mobility=deps.mobility,
            skills_dir=deps.skills_dir,
            skill_variants=skill_variants_for(image_gen_provider=self.cfg.image_gen.provider),
            doctrine_store=deps.doctrine_store,
            workspaces_of=deps.workspaces_of,
            profile=deps.profile_portal, profile_screen=deps.profile_screen,
            profile_scopes_of=deps.profile_scopes_of,
            documents=deps.documents, rooms_of=deps.rooms_of,
            blobs=deps.blobs,
            room_label=deps.room_label, artifacts=deps.artifacts,
        )
        # OTP routes require the configured bearer token.
        if deps.otp is not None:
            register_otp_routes(health_app, otp=deps.otp, api_token=deps.otp_api_token)
        await mount_management(health_app, cfg=self.cfg, services=deps.managed_services,
                               link_delivery=deps.managed_link_delivery)
        # Voice transcripts take the typed Discord ingest path. Controller events require a
        # consumer.
        register_voice(
            health_app, ingest=deps.dispatcher.on_message,
            # A guild's speech is recorded in the room the operator marked
            # `voice = true`. Passed as the resolved id, or None to refuse;
            # `nora.web` never sees a `Policy`.
            resolve_voice_room=deps.resolve_voice_room,
            on_voice_event=(
                deps.voice_event_consumer.consume
                if deps.voice_event_consumer is not None else None
            ),
        )
        # Register on the authenticated health app before serve freezes the aiohttp router.
        if deps.bridge_runtime is not None:
            register_bridge_routes(health_app, runtime=deps.bridge_runtime)
        await self._serve_http(health_app)

        self._start_clocks()
        # The deploy and every doctrine and Dreamer load, for `nora snapshot
        # --at T`; the config files were recorded at composition, before
        # anything served. Spawned, never awaited: a failure costs rows only.
        recorder = RevisionRecorder(
            store=deps.revisions, doctrine=deps.doctrine_store,
            dreamer=deps.dreamer_instructions, metrics=deps.metrics, config_files=(),
        )
        deps.background.spawn(self._record_revisions(
            recorder, started_at=datetime.fromtimestamp(started_at, tz=UTC),
        ))
        deps.background.spawn(self._update_last_event_age())
        # Spawned, not awaited: it writes to the record store the ingest path audits through, and a
        # slow or failing backfill must not delay the adapters coming up.
        deps.background.spawn(self._adopt_pending())
        if keeps_horizons(self.cfg):
            deps.background.spawn(runtime.prune_loop(
                deps.audit, deps.metrics, interval_seconds=PRUNE_INTERVAL_SECONDS,
            ))
        else:
            log.info("retention sweep disabled (store.prune_enabled = false)")
        if deps.memory_embed is not None:
            deps.background.spawn(runtime.graph_embed_loop(
                deps.memory_embed, deps.metrics,
                interval_seconds=self.cfg.memory.index.refresh_seconds,
            ))
        # Eval subjects compose the graph without starting its wake poller.
        if deps.wake_poller is not None and not self.driven:
            await deps.wake_poller.recover()
            deps.background.spawn(deps.wake_poller.run())
        else:
            log.info("graph wake not composed for this subject")
        if deps.oauth_keepalive is not None:
            deps.oauth_keepalive.start(deps.background.spawn)
        activity = getattr(deps.self_presence, "activity", None)
        if activity is not None and not self.driven:
            deps.background.spawn(activity.run())
        if deps.social_poller is not None and not self.driven:
            deps.background.spawn(deps.social_poller.run())
            for beside in (deps.social_perception, deps.recognition_loop):
                if beside is not None:
                    deps.background.spawn(beside.run())
        else:
            log.info("social poller disabled ([social.poll] enabled = false)")
        # A story frame's bytes go at their bound even with the poller off.
        if deps.story_expiry is not None and not self.driven:
            deps.background.spawn(deps.story_expiry.run())
        else:
            log.info("story media expiry off ([social] story_expiry_enabled = false)")
        for loop in () if self.driven else deps.area_loops:
            deps.background.spawn(loop.run())
        # Composition builds the computer session sweeper only while `[computer] enabled`.
        if deps.computer_sweeper is not None and deps.computer_lifecycle is None:
            deps.background.spawn(runtime.computer_sweep_loop(
                deps.computer_sweeper, deps.metrics, interval_seconds=deps.computer_sweep_seconds))
        # The scoped computer's queue and tab sweep ([computer.scoped]):
        # composition builds the one lifecycle owner while the scoped
        # runtime is on; `__main__` and the eval subject share it.
        if deps.computer_lifecycle is not None:
            deps.computer_lifecycle.start(deps.background)
        if deps.computer_probe is not None:
            deps.background.spawn(runtime.computer_probe_loop(
                deps.computer_probe, deps.metrics,
                interval_seconds=COMPUTER_PROBE_INTERVAL_SECONDS,
            ))
        deps.background.spawn(runtime.debounce_sweep_loop(
            deps.debounce, deps.metrics,
            interval_seconds=DEBOUNCE_SWEEP_INTERVAL_SECONDS,
            ttl_seconds=DEBOUNCE_SWEEP_TTL_SECONDS))
        # Supervise each platform independently so a stalled gateway cannot block others. In bridge
        # mode listen idles because the elected stream reader owns inbound traffic.
        self._start_bridge()

        if self.cfg.identity.backend == "managed":
            deps.background.spawn(deps.managed_services.run_reconciliation(
                interval_seconds=self.cfg.identity.onboarding.retry_seconds))
        if deps.onboarding is not None:
            deps.background.spawn(deps.onboarding.run())

        self.start_platform_recovery()
        adapter_tasks = runtime.start_adapters(
            deps.background,
            [
                runtime.SupervisedAdapter(
                    platform=adapter.platform,
                    # A degraded platform listens only once its identity is in.
                    listen=functools.partial(
                        _listen_when_live, deps.registry, adapter,
                        _listen_kwargs(deps, adapter)),
                )
                for adapter in deps.registry
            ],
            deps.metrics,
        )
        try:
            await asyncio.gather(*adapter_tasks)
        finally:
            if deps.computer_lifecycle is not None:
                await deps.computer_lifecycle.close()
            await deps.background.cancel_all()

    async def _serve_http(self, health_app: Any) -> None:
        """Start the health listener and, when configured, the loopback private API door."""
        self._health_runner = await serve(health_app, self.cfg.obs.metrics.port)
        self._api_runner = await open_private_door(
            self.deps, token=self.cfg.credentials.get(OPERATOR_TOKEN_ENV, ""),
            services=self.services)

    def _start_clocks(self) -> None:
        deps = self.deps
        deps.background.spawn(heartbeat(deps.metrics))
        deps.background.spawn(runtime.event_loop_lag_loop(deps.metrics))
        if deps.health_recorder is not None:
            deps.background.spawn(record_model_forever(deps.model_answers, deps.health_recorder))
        if self.cfg.heartbeat.enabled and not self.driven:
            deps.background.spawn(deps.proactive_poller.run())
        if deps.graph_observe is not None and not self.driven:
            deps.background.spawn(deps.graph_observe.run())
        if deps.owed_readings is not None and not self.driven:
            deps.background.spawn(deps.owed_readings.run())
        if deps.lapsed_files is not None and not self.driven:
            deps.background.spawn(runtime.prune_loop(
                deps.lapsed_files, deps.metrics, interval_seconds=PRUNE_INTERVAL_SECONDS))
        # Codes are made and sent here, where the accounts' platforms are held; any process
        # sharing the database may record the request.
        if deps.otp is not None and not self.driven:
            deps.background.spawn(deps.otp.send_forever(
                interval_seconds=OTP_SEND_INTERVAL_SECONDS))
        if self.cfg.identity.backend == "managed" and not self.driven:
            deps.background.spawn(notice_sender(self.cfg, deps).send_forever(
                interval_seconds=LINK_NOTICE_INTERVAL_SECONDS))
        if deps.drafts is not None and not self.driven:
            deps.background.spawn(deps.drafts.send_forever())
            deps.background.spawn(runtime.prune_loop(
                deps.drafts, deps.metrics, interval_seconds=PRUNE_INTERVAL_SECONDS))

    def _start_bridge(self) -> None:
        """Work on messages, its inspection and the record of whether it goes on: a task each."""
        deps = self.deps
        bridge = deps.bridge_runtime
        if bridge is None:
            return
        deps.background.spawn(bridge.run())
        # Inspection ticks beside the reader and stops on the same _stop.
        deps.background.spawn(bridge.inspect_forever())
        if deps.health_recorder is not None:
            deps.background.spawn(record_messages_forever(bridge.health, deps.health_recorder))

    async def _adopt_pending(self) -> None:
        """Discard counts to satisfy the background task's None return contract."""
        if self.driven:
            return
        deps = self.deps
        await adoption.backfill(
            audit=deps.audit, persons=deps.persons, metrics=deps.metrics,
            start_delay_seconds=ADOPTION_START_DELAY_SECONDS,
        )

    async def _update_last_event_age(self) -> None:
        """Keep Signal's age series unlabelled, since a label breaks bare-name selectors."""
        recorder = self.deps.health_recorder
        while True:
            await asyncio.sleep(SAMPLE_SECONDS)
            for adapter in self.deps.registry:
                try:
                    health = await adapter.health()
                except Exception:
                    # A gauge never takes the loop down: one adapter's failing
                    # health() must not stop the others being published.
                    log.exception("health() failed for adapter %s", adapter.platform)
                    if recorder is not None:
                        await recorder.unknown(adapter.platform)
                    continue
                # The same sample, recorded as a transition when the state changed:
                # source health is Record.
                if recorder is not None:
                    await recorder.sample(health)
                age = health.last_event_age_seconds
                if age is None:
                    continue
                self.deps.metrics.gauge(
                    "nora_adapter_last_event_age_seconds", age, platform=adapter.platform,
                )
                if adapter.platform == "signal":
                    self.deps.metrics.gauge("nora_last_event_age_seconds", age)

    @staticmethod
    async def _record_revisions(recorder: RevisionRecorder, *, started_at: datetime) -> None:
        await recorder.record_start(started_at=started_at)
        await recorder.watch()

    async def shutdown(self) -> None:
        await lifecycle.close_dependencies(
            self.deps, health_runner=self._health_runner, api_runner=self._api_runner,
        )


async def _listen_when_live(registry: Any, adapter: Any, kwargs: dict[str, Any]) -> None:
    """Await the platform's liveness gate, then listen (platform-liveness.md)."""
    await registry.wait_live(adapter.platform)
    await adapter.listen(**kwargs)


def _listen_kwargs(deps: Dependencies, adapter: Any) -> dict[str, Any]:
    """One adapter's `listen(**)` kwargs — bare `on_message` absent onboarding."""
    on_message = deps.dispatcher.on_message
    if deps.onboarding is None:
        return {"on_message": on_message}
    return deps.onboarding.listen_extras(adapter, on_message=on_message)


def build_parser() -> argparse.ArgumentParser:
    """Accept --config before or after the subcommand. SUPPRESS prevents a missing subcommand flag
    from overwriting the global value."""
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument("--config", default=argparse.SUPPRESS)

    parser = argparse.ArgumentParser(prog="nora")
    parser.add_argument("--config", default="config.toml")
    subparsers = parser.add_subparsers(dest="command")
    cli.add_subcommands(subparsers, parent)
    cli.add_migrate_subcommand(subparsers, parent)
    door = subparsers.add_parser(
        "public-door", parents=[parent],
        help="serve Nora's public API door on its own, as [api.public] says",
    )
    door.set_defaults(func=_public_door)
    work = subparsers.add_parser(
        "work-door", parents=[parent],
        help="run Nora without her loops: she does one piece of recorded work for each POST /work",
    )
    work.add_argument("--port", type=int, default=WORK_DOOR_PORT)
    work.set_defaults(func=_work_door)
    return parser


async def work_door_process(
    config_path: Path, *, port: int, telegram: TelegramInside | None = None, **ports: int,
) -> WorkDoorProcess:
    """Nora composed without her loops, behind the door that asks her for work."""
    telegram = telegram or TelegramInside()
    app = None
    try:
        app = await build_app(config_path, loops=False, beside=telegram.open)
        return WorkDoorProcess(app.cfg, app.deps, app.services, unwrap=unwrapped, port=port,
                               telegram=telegram, **ports)
    except BaseException:
        if app is not None:
            await app.shutdown()
        await telegram.close()
        raise


async def _work_door(args: argparse.Namespace) -> int:
    try:
        await run_until_stopped(await work_door_process(Path(args.config), port=args.port))
    except StartupError as exc:
        print(f"work door not started: {exc}", file=sys.stderr)
        return 1
    return 0


async def _public_door(args: argparse.Namespace) -> int:
    """Serve the public door until a stop signal; refused, it opens no port and exits 1."""
    from .app.public_door_process import (
        PublicDoorStartupError,
        public_door_process,
        start_tracing,
    )

    try:
        process = public_door_process(Path(args.config))
        logging_cfg = process.cfg.obs.logging
        setup_logging(level=logging_cfg.level, format=logging_cfg.format,
                      secrets=process.cfg.redaction_values())
        start_tracing(process.cfg)
        await run_until_stopped(process)
    except PublicDoorStartupError as exc:
        print(f"public door not started: {exc}", file=sys.stderr)
        return 1
    return 0


class _Serving(Protocol):
    async def run(self) -> None: ...

    async def shutdown(self) -> None: ...


async def run_until_stopped(
    app: _Serving, *, signals: Sequence[signal.Signals] = STOP_SIGNALS,
) -> None:
    """On the first stop signal, cancel new work and unwind through shutdown even on Docker SIGTERM.
    Restore default handlers so a second signal can force exit."""
    loop = asyncio.get_running_loop()
    serving = asyncio.ensure_future(app.run())
    stopping: list[signal.Signals] = []

    def _stop(received: signal.Signals) -> None:
        stopping.append(received)
        log.warning("received %s: stopping (a second signal ends the process at once)",
                    received.name)
        for sig in signals:
            loop.remove_signal_handler(sig)
        serving.cancel()

    for sig in signals:
        loop.add_signal_handler(sig, _stop, sig)
    try:
        await serving
    except asyncio.CancelledError:
        if not stopping:
            raise
    finally:
        for sig in signals:
            loop.remove_signal_handler(sig)
        await app.shutdown()


def main() -> int:
    args = build_parser().parse_args()
    if getattr(args, "func", None) is not None:
        return cli.run(args)

    async def _run() -> None:
        app = await build_app(Path(args.config))
        await run_until_stopped(app)

    try:
        asyncio.run(_run())
    except StartupError as exc:
        print(f"startup failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
