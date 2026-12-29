"""Start the Discord bridge: the Gateway connection, the slash commands, the player, the voice hub
and its part of Nora's API (docs/design/platform/README.md). It never opens a voice connection: the
audio controllers do. They and the player are built only with `[platforms.discord] mode = "bridge"`,
which is what makes the app give them up, so there is never a second owner. Settings come from the
environment and from the deployment's own config.toml, `--config`."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
from dataclasses import replace
from pathlib import Path
from typing import Any

import redis.asyncio as aioredis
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
from nora.platform.bridge.projection import projected_room_unit
from nora.platform.bridge.queue import StreamProducer, stream_name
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

log = logging.getLogger("discord-bridge")
PLATFORM = "discord"

CORRELATION_KEY = bytes.fromhex(os.environ["NORA_BRIDGE_CORRELATION_KEY"])
KEY_VERSION = int(os.environ.get("NORA_BRIDGE_CORRELATION_KEY_VERSION", "1"))
# Required, explicit, opaque — never "default", never derived from a platform
# id: the stream leg must equal the app's [platforms.discord] account_key or
# producer and reader silently name different streams.
BOT_TOKEN = os.environ.get("DISCORD_BOT_TOKEN", "")  # none: it only waits, streaming nothing
ACCOUNT_KEY = os.environ.get("NORA_BRIDGE_ACCOUNT_KEY", "")
if BOT_TOKEN and (not ACCOUNT_KEY or ACCOUNT_KEY == "default" or not ACCOUNT_KEY.replace(
        "-", "").replace("_", "").isalnum()):
    raise SystemExit(
        "NORA_BRIDGE_ACCOUNT_KEY must be a set, opaque [a-z0-9_-] value")
STREAM = stream_name(PLATFORM, ACCOUNT_KEY)
# Nora may ask for the player and for speech here too, and the audio controllers report to them.
SERVICES = services_from_env(
    os.environ,
    herself=replace(NORA, contracts=NORA.contracts | {ContractName.VOICE},
                    kinds=NORA.kinds | PLAYER_CALLS),
    more={"NORA_BRIDGE_CONTROLLER_RECOGNISER": CONTROLLER})
DATABASE_URL = os.environ["DATABASE_URL"]
PORT = int(os.environ.get("NORA_BRIDGE_PORT", "18093"))
JOURNAL_PATH = Path(os.environ["NORA_BRIDGE_JOURNAL"])
JOURNAL = Journal(JOURNAL_PATH)
INTAKE = IntakeSettings.from_env(os.environ)  # None: the queue; both or neither: no start
PROJ_DIR = Path(os.environ.get("NORA_BRIDGE_PROJECTION_DIR", "/bridge-projection"))
CUSTODY_DIR = (
    Path(os.environ["NORA_BRIDGE_ATTACH_DIR"])
    if os.environ.get("NORA_BRIDGE_ATTACH_DIR") else None)
if CUSTODY_DIR is not None:
    # `write_bytes` on an absent dir silently drops every inbound attachment
    # (the custody write is best-effort and only logs) — create it once, at
    # the boundary that owns it, like Journal's parent mkdir.
    CUSTODY_DIR.mkdir(parents=True, exist_ok=True)
API_BASE = os.environ.get("DISCORD_API_BASE", DEFAULT_API_BASE)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="discord-bridge")
    parser.add_argument(
        "--config", default="config.toml",
        help="the deployment's config.toml (mounted read-only in compose)")
    return parser.parse_args(argv)


def _client() -> Any:
    """A fresh `discord.Client` per connection attempt — the same
    single-use rule `DiscordAdapter.listen` documented: `start()` on a
    closed client returns immediately, so an attempt owns its instance."""
    import discord
    discord.http.Route.BASE = API_BASE.rstrip("/")  # it signs in where the sends go
    intents = discord.Intents.default()
    intents.message_content = True
    intents.members = True          # privileged; the roster/member reads need it
    intents.presences = True        # privileged; member_presence needs it
    intents.guild_scheduled_events = True  # scheduled-event observations
    # `socket_raw_receive` — the boundary where the Gateway dispatch
    # sequence (`s`) is still attached; the bridge reads it for the
    # clockless reaction identities Discord's parsed events drop.
    return discord.Client(intents=intents, enable_debug_events=True)


def _voice_graph(
        cfg: Any, engine: Any, effects: memory.EffectRecorder,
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
            spawn=asyncio.ensure_future,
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


async def main() -> None:
    if not BOT_TOKEN:  # no Gateway client, player, journal reader or database
        # Without the voice contract `SERVICES` names, as there is no player to serve it.
        await serve_not_set_up(PLATFORM, services=services_from_env(os.environ), port=PORT)
        return
    cfg = config.load(Path(_parse_args().config), require_secrets=False, reads_settings=False)
    engine = start_database(DATABASE_URL, migrate_at_start=cfg.store.migrate_at_start,
                            keep_connections=cfg.store.keep_connections)
    envelope = memory.wire.bridge_act_envelope(engine)
    effects = memory.EffectRecorder(envelope)

    admission = AdmissionList(PROJ_DIR / f"{PLATFORM}.json")

    def room_unit(room: str) -> str | None:
        return projected_room_unit(admission.path, admission.read(), room)

    command_acts = DiscordCommandActs(envelope, room_unit=room_unit)
    hub, manager = _voice_graph(cfg, engine, effects)
    voice_guild_ids = hub.guild_ids if hub is not None else frozenset()

    producer: StreamProducer | IntakeProducer = (
        INTAKE.producer(JOURNAL_PATH) if INTAKE is not None
        else StreamProducer(aioredis.from_url(os.environ["NORA_REDIS_URL"]), STREAM))
    metrics = Metrics()
    # The shared durable halves (nora.platform.bridge.service) — the same
    # collaborators Signal runs: the ONE journal→stream publisher (capture
    # never enqueues directly; the head blocks on a Redis failure and
    # retries without a restart, so a recovered outage can never let a new
    # event outrun an older journaled one), the capture sink that appends
    # and wakes it, and the ledger-fenced action service whose executor is
    # the REAL Discord REST path — SDK send/react/edit/typing semantics
    # stay behind `DiscordRestActionService`, never reimplemented.
    publisher = JournalPublisher(
        journal=JOURNAL, producer=producer, metrics=metrics)
    clearing = clearing_of(
        journal=JOURNAL, journal_path=JOURNAL_PATH, publisher=publisher, producer=producer,
        store=SqlBridgeStore(engine), folders=(CUSTODY_DIR,) if CUSTODY_DIR is not None else ())
    bridge = DiscordBridge(
        services=SERVICES, account_key=ACCOUNT_KEY, metrics=metrics,
        client_factory=_client,
        bot_token=BOT_TOKEN,
        api_base=API_BASE,
        capture=JournalCaptureSink(
            journal=JOURNAL, publisher=publisher, metrics=metrics),
        publisher=publisher,
        journal=JOURNAL,
        correlation_key=CORRELATION_KEY, key_version=KEY_VERSION,
        custody_dir=CUSTODY_DIR,
        projection=admission.read, first_account=admission.first_account,
        manager=manager, hub=hub, voice_guild_ids=voice_guild_ids,
        command_acts=command_acts,
    )
    records = BridgeActionRecords(DurableActionService(
        store=SqlBridgeStore(engine), platform=PLATFORM,
        account_key=ACCOUNT_KEY,
        execute=DiscordRestActionService(bridge).run,
        receipt_intents=lambda: receipt_intent_ids(JOURNAL), ops=ACTIONS,
        metrics=metrics, effects=effects, room_unit=room_unit), source=f"{PLATFORM}-bridge")
    bridge.attach(records=records, beside=Beside(*player_part(
            VoicePlayer(tool=bridge.tool, manager=manager, hub=hub, rooms=bridge.admitted_rooms,
                        admits=bridge.admit_requester),
            records=JOURNAL_PATH.with_name("voice-operations.sqlite"),
            source=f"{PLATFORM}-bridge")))

    app = bridge.routes()
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()  # noqa: S104 — private nora network, token-authed
    log.info("discord-bridge serving :%d (account_key=%s)", PORT, ACCOUNT_KEY)
    try:
        await _serve(bridge, clearing)
    finally:
        await end_serving(runner, records)
        with contextlib.suppress(TimeoutError):  # Discord may leave its goodbye unanswered
            await asyncio.wait_for(bridge.close(), timeout=3)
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


def _bootstrap_obs(config_path: str) -> None:
    """Logging and tracing as `nora/__main__.py` starts them, from the same config.toml."""
    try:
        cfg = config.load(Path(config_path), require_secrets=False, reads_settings=False)
    except Exception:  # noqa: BLE001 — logging must still come up on a bad config
        cfg = None
    from nora.obs.logging import setup_logging

    if cfg is not None:
        setup_logging(service="discord-bridge", level=cfg.obs.logging.level,
                      format=cfg.obs.logging.format,
                      secrets=cfg.redaction_values())
    else:
        setup_logging(service="discord-bridge", level="INFO", format="json", secrets=[])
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
