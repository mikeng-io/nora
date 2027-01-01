"""Start the Discord bridge: the Gateway connection, the slash commands, the player, the voice hub
and its part of Nora's API (docs/design/platform/README.md). It never opens a voice connection: the
audio controllers do. They and the player are built only with `[platforms.discord] mode = "bridge"`,
which is what makes the app give them up, so there is never a second owner. Settings come from the
environment and from the deployment's own config.toml, `--config`."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import functools
import logging
import os
from collections.abc import Coroutine
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from aiohttp import web

import nora.memory as memory
from nora import config
from nora.app.stopping import until_stopped
from nora.domain.api import ContractName
from nora.infra.music.ytdlp_source import YtDlpSource
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.migrations_runner import start_database
from nora.infra.sql.music_queue import SqlMusicQueueStore
from nora.infra.sql.music_session import SqlMusicSessionStore
from nora.infra.voice.http_controller import VoiceControllerClient
from nora.infra.voice.hub import VoiceControllerHub
from nora.obs.metrics import Metrics
from nora.platform.bridge.admission import AdmissionList
from nora.platform.bridge.clearing import Clearing, clearing_of
from nora.platform.bridge.intake import IntakeProducer, IntakeSettings
from nora.platform.bridge.journal import Journal
from nora.platform.bridge.operations import BridgeActionRecords
from nora.platform.bridge.own_credential import (
    CREDENTIAL_ENV,
    PrivateDoor,
    say_at_host,
    serve_with_own,
)
from nora.platform.bridge.projection import projected_room_unit
from nora.platform.bridge.service import (
    DurableActionService,
    JournalCaptureSink,
    JournalPublisher,
    receipt_intent_ids,
)
from nora.platform.bridge.serving import (
    NORA,
    Beside,
    end_serving,
    require_account_key,
    serve_not_set_up,
    services_from_env,
)
from nora.platform.discord.bridge_app import (
    ACTIONS,
    DiscordBridge,
    DiscordRestActionService,
)
from nora.platform.discord.command_acts import DiscordCommandActs
from nora.platform.discord.music_manager import MusicPlayerManager
from nora.platform.discord.send import DEFAULT_API_BASE
from nora.voice import CONTROLLER, PLAYER_CALLS, VoicePlayer, player_part
from nora.web.v1.services import Services

log = logging.getLogger("discord-bridge")
PLATFORM = "discord"

TOKEN_ENV = "DISCORD_BOT_TOKEN"  # noqa: S105 — names a variable, not a secret


@dataclass(frozen=True)
class DiscordBridgeConfig:
    """What the environment says. The account key is opaque and the same as `[platforms.discord]
    account_key`, or the bridge and Nora silently name different streams."""

    account_key: str
    services: Services
    bot_token: str = field(repr=False)
    api_base: str
    port: int
    intake: IntakeSettings
    database_url: str = field(repr=False)
    journal_path: Path
    projection_dir: Path
    custody_dir: Path | None
    correlation_key: bytes = field(repr=False)
    key_version: int


def config_from_env(env: dict[str, str]) -> DiscordBridgeConfig:
    account_key = require_account_key(env)
    bot_token = env.get(TOKEN_ENV, "")
    if not bot_token:
        raise SystemExit(f"{TOKEN_ENV} is required")
    attachments = env.get("NORA_BRIDGE_ATTACH_DIR")
    return DiscordBridgeConfig(
        account_key=account_key,
        # Nora may ask for the player and for speech here too, and the audio controllers report
        # to them.
        services=services_from_env(
            env,
            herself=replace(NORA, contracts=NORA.contracts | {ContractName.VOICE},
                            kinds=NORA.kinds | PLAYER_CALLS),
            more={"NORA_BRIDGE_CONTROLLER_RECOGNISER": CONTROLLER}),
        bot_token=bot_token,
        # The host's alone: the token goes wherever this points.
        api_base=env.get("DISCORD_API_BASE", DEFAULT_API_BASE),
        port=_port(env),
        intake=IntakeSettings.from_env(env),
        database_url=env["DATABASE_URL"],
        journal_path=Path(env["NORA_BRIDGE_JOURNAL"]),
        projection_dir=Path(env.get("NORA_BRIDGE_PROJECTION_DIR", "/bridge-projection")),
        custody_dir=Path(attachments) if attachments else None,
        correlation_key=bytes.fromhex(env["NORA_BRIDGE_CORRELATION_KEY"]),
        key_version=int(env.get("NORA_BRIDGE_CORRELATION_KEY_VERSION", "1")),
    )


def _port(env: dict[str, str]) -> int:
    return int(env.get("NORA_BRIDGE_PORT", "18093"))


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="discord-bridge")
    parser.add_argument(
        "--config", default="config.toml",
        help="the deployment's config.toml (mounted read-only in compose)")
    return parser.parse_args(argv)


def _client(api_base: str) -> Any:
    """A fresh `discord.Client` per connection attempt — the same
    single-use rule `DiscordAdapter.listen` documented: `start()` on a
    closed client returns immediately, so an attempt owns its instance."""
    import discord
    discord.http.Route.BASE = api_base.rstrip("/")  # it signs in where the sends go
    intents = discord.Intents.default()
    intents.message_content = True
    intents.members = True          # privileged; the roster/member reads need it
    intents.presences = True        # privileged; member_presence needs it
    intents.guild_scheduled_events = True  # scheduled-event observations
    # `socket_raw_receive` — the boundary where the Gateway dispatch
    # sequence (`s`) is still attached; the bridge reads it for the
    # clockless reaction identities Discord's parsed events drop.
    return discord.Client(intents=intents, enable_debug_events=True)


class _Spawned:
    """The player's own tasks. They end with the connection they were started for, because the
    process can outlive it and have a player of another one."""

    def __init__(self) -> None:
        self._running: set[asyncio.Task[None]] = set()
        self._ended = False

    def spawn(self, work: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        task = asyncio.ensure_future(work)
        self._running.add(task)
        task.add_done_callback(self._running.discard)
        if self._ended:  # an event of Discord's that was still being handled
            task.cancel()
        return task

    async def end(self) -> None:
        self._ended = True
        if running := set(self._running):
            for task in running:
                task.cancel()
            await asyncio.wait(running)


def _voice_graph(
        cfg: Any, engine: Any, effects: memory.EffectRecorder, spawned: _Spawned,
) -> tuple[VoiceControllerHub | None, MusicPlayerManager | None]:
    """The hub and the player, only in the mode in which the app gives them up."""
    owns_voice = (
        cfg.platforms.discord.enabled
        and getattr(cfg.platforms.discord, "mode", "direct") == "bridge")
    if not owns_voice:
        return None, None
    # ONE hub — the external controllers own voice connections and playout;
    # the hub owns adoption/reconciliation and the generation every call
    # addresses. `guild_ids` IS the join allow-list, the same object the app
    # handed `voice_guild_ids` — `[speech.tts] sidecars`, read canonically.
    credential = os.environ.get(cfg.speech.tts.controller_credential_env, "")
    if cfg.speech.tts.sidecars and not credential:
        log.error("%s is not set: every audio controller will refuse this bridge",
                  cfg.speech.tts.controller_credential_env)
    hub = (
        VoiceControllerHub({
            guild_id: VoiceControllerClient(endpoint, credential, effects=effects)
            for guild_id, endpoint in cfg.speech.tts.sidecars_by_guild.items()})
        if cfg.speech.tts.sidecars else None)
    # ONE manager — the deterministic surface's only mutation path. Wired
    # exactly as the app's composition did: existing SQL stores, the real
    # track source, and the hub's probes so liveness/generation teardown
    # reconcile the same way.
    manager = (
        MusicPlayerManager(
            queue_store=SqlMusicQueueStore(engine, effects=effects),
            session_store=SqlMusicSessionStore(engine),
            track_source=YtDlpSource(),
            idle_timeout_seconds=cfg.music.idle_timeout_seconds,
            spawn=spawned.spawn,
            autoplay_enabled=cfg.music.autoplay_enabled,
            autoplay_prewarm_seconds=cfg.music.autoplay_prewarm_seconds,
            playback_probe=hub.expected_playback_id if hub is not None else None,
            read_playback=hub.read_playback if hub is not None else None,
            room_probe=hub.channel_for if hub is not None else None,
            generation_probe=hub.generation_for if hub is not None else None,
            drop_voice_session=hub.drop if hub is not None else None,
            exit_voice_session=hub.exit if hub is not None else None,
        )
        if cfg.music.enabled else None)
    return hub, manager


def _deployment() -> Any:
    return config.load(Path(_parse_args().config), require_secrets=False, reads_settings=False)


async def run(settings: DiscordBridgeConfig) -> None:
    """Until it is cancelled. Then it let go of Discord, the port, the journal and the database."""
    cfg = _deployment()
    if settings.custody_dir is not None:
        # A write into a missing folder drops the attachment and only logs.
        settings.custody_dir.mkdir(parents=True, exist_ok=True)
    journal = Journal(settings.journal_path)
    engine = start_database(settings.database_url, migrate_at_start=cfg.store.migrate_at_start,
                            keep_connections=cfg.store.keep_connections)
    envelope = memory.wire.bridge_act_envelope(engine)
    effects = memory.EffectRecorder(envelope)

    admission = AdmissionList(settings.projection_dir / f"{PLATFORM}.json")

    def room_unit(room: str) -> str | None:
        return projected_room_unit(admission.path, admission.read(), room)

    command_acts = DiscordCommandActs(envelope, room_unit=room_unit)
    spawned = _Spawned()
    hub, manager = _voice_graph(cfg, engine, effects, spawned)
    voice_guild_ids = hub.guild_ids if hub is not None else frozenset()

    producer: IntakeProducer = settings.intake.producer(settings.journal_path)
    metrics = Metrics()
    # Shared durable halves: journal→intake publisher, capture sink, and ledger-fenced actions.
    publisher = JournalPublisher(
        journal=journal, producer=producer, metrics=metrics)
    clearing = clearing_of(
        journal=journal, journal_path=settings.journal_path, publisher=publisher,
        producer=producer, store=SqlBridgeStore(engine),
        folders=(settings.custody_dir,) if settings.custody_dir is not None else ())
    bridge = DiscordBridge(
        services=settings.services, account_key=settings.account_key, metrics=metrics,
        client_factory=functools.partial(_client, settings.api_base),
        bot_token=settings.bot_token,
        api_base=settings.api_base,
        capture=JournalCaptureSink(
            journal=journal, publisher=publisher, metrics=metrics),
        publisher=publisher,
        journal=journal,
        correlation_key=settings.correlation_key, key_version=settings.key_version,
        custody_dir=settings.custody_dir,
        projection=admission.read, first_account=admission.first_account,
        manager=manager, hub=hub, voice_guild_ids=voice_guild_ids,
        command_acts=command_acts,
    )
    records = BridgeActionRecords(DurableActionService(
        store=SqlBridgeStore(engine), platform=PLATFORM,
        account_key=settings.account_key,
        execute=DiscordRestActionService(bridge).run,
        receipt_intents=lambda: receipt_intent_ids(journal), ops=ACTIONS,
        metrics=metrics, effects=effects, room_unit=room_unit), source=f"{PLATFORM}-bridge")
    bridge.attach(records=records, beside=Beside(*player_part(
            VoicePlayer(tool=bridge.tool, manager=manager, hub=hub, rooms=bridge.admitted_rooms,
                        admits=bridge.admit_requester),
            records=settings.journal_path.with_name("voice-operations.sqlite"),
            source=f"{PLATFORM}-bridge")))

    runner = web.AppRunner(bridge.routes(), access_log=None)
    try:
        await runner.setup()
        await web.TCPSite(runner, "0.0.0.0", settings.port).start()  # noqa: S104 — private nora network, token-authed
        log.info("discord-bridge serving :%d (account_key=%s)",
                 settings.port, settings.account_key)
        await _serve(bridge, clearing)
    finally:
        await end_serving(runner, records)
        with contextlib.suppress(TimeoutError):  # Discord may leave its goodbye unanswered
            await asyncio.wait_for(bridge.close(), timeout=3)
        publisher.stop()  # also where that goodbye is still waited for
        await spawned.end()
        await producer.close()
        await engine.dispose()


async def _serve(bridge: DiscordBridge, clearing: Clearing) -> None:
    clears = asyncio.ensure_future(clearing.run())
    try:
        await _stay_connected(bridge)
    finally:
        clears.cancel()


async def _stay_connected(bridge: DiscordBridge) -> None:
    # The supervised loop `DiscordBridge.start`'s docstring names: the /v1
    # site and the journal→stream publisher outlive a dead Gateway session
    # (a bad token, an upstream outage) instead of crash-looping the whole
    # process — that is what keeps inbound durably receivable while the app
    # is replaced.
    backoff = 1.0
    while True:
        try:
            await bridge.start()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — supervisor boundary; logged by type
            log.error(
                "discord gateway listener failed (%s); retrying in %.0fs",
                type(exc).__name__, backoff)
        else:
            log.warning("discord gateway listener returned; reconnecting")
            backoff = 1.0
        # `close()` releases the client AND the publisher; `start()` rebuilds
        # both — a clean client object is the only safe retry surface
        # (discord.py clients are single-use).
        with contextlib.suppress(Exception):
            await bridge.close()
        await asyncio.sleep(backoff)
        backoff = min(backoff * 2, 60.0)


def _waiting(env: dict[str, str]) -> Coroutine[Any, Any, None]:
    # Without the voice contract, as there is no player to serve it.
    return serve_not_set_up(PLATFORM, services=services_from_env(env), port=_port(env))


async def _with_the_hosts(env: dict[str, str], door: PrivateDoor) -> None:
    telling = asyncio.ensure_future(say_at_host(door))
    try:
        await run(config_from_env(env))
    finally:
        telling.cancel()


def serving(env: dict[str, str]) -> Coroutine[Any, Any, None]:
    """The bridge, or without a bot token the wait for one: no Gateway client, player, journal or
    database. Where it was told of Nora's private door, it takes there what was given to her."""
    door = PrivateDoor.from_env(env)
    if env.get(TOKEN_ENV):
        return run(config_from_env(env)) if door is None else _with_the_hosts(env, door)
    if door is None:
        return _waiting(env)
    if env.get("NORA_BRIDGE_INTAKE_CREDENTIAL"):
        config_from_env({**env, TOKEN_ENV: "none"})  # a wrong setting stops the start
        _deployment()
    return serve_with_own(
        door, waiting=lambda: _waiting(env),
        running=lambda token: run(config_from_env({**env, TOKEN_ENV: token})))


async def main() -> None:
    await serving(dict(os.environ))


def _bootstrap_obs(config_path: str) -> None:
    """Logging and tracing as `nora/__main__.py` starts them, from the same config.toml."""
    try:
        cfg = config.load(Path(config_path), require_secrets=False, reads_settings=False)
    except Exception:  # noqa: BLE001 — logging must still come up on a bad config
        cfg = None
    from nora.obs.logging import setup_logging

    own = [value for name in (TOKEN_ENV, "NORA_BRIDGE_CORRELATION_KEY", CREDENTIAL_ENV)
           if (value := os.environ.get(name, ""))]
    if cfg is not None:
        setup_logging(service="discord-bridge", level=cfg.obs.logging.level,
                      format=cfg.obs.logging.format,
                      secrets=[*cfg.redaction_values(), *own])
    else:
        setup_logging(service="discord-bridge", level="INFO", format="json", secrets=own)
    if cfg is None:
        return
    from nora.obs.bootstrap import start_tracing

    start_tracing(
        cfg.obs.tracing, service_name="discord-bridge",
        service_version=os.environ.get("OTEL_SERVICE_VERSION", ""),
        environment=cfg.obs.errors.environment, credentials=cfg.credentials)


if __name__ == "__main__":
    _bootstrap_obs(_parse_args().config)
    asyncio.run(until_stopped(main()))
    from nora.obs.bootstrap import end_tracing

    end_tracing()
