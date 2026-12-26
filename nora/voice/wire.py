import asyncio
import functools
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import nora.memory as memory
from nora.app.bridge_reader import hand_on_once, record_intake_event
from nora.app.composition_helpers import _music_channel_of, _reasoning_effort
from nora.app.raw_clients import _AgentCompletionClient, _NormaliseOnly
from nora.doctrine.loader import DoctrineStore
from nora.domain.models import NormalizedMessage
from nora.domain.ports import DiscordPresenceSource, Speaker, VoicePresenceSource
from nora.infra.music import YtDlpSource
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.music_queue import SqlMusicQueueStore
from nora.infra.sql.music_session import SqlMusicSessionStore
from nora.infra.tts import TextFormatter as SpeechTextFormatter
from nora.infra.voice.http_controller import VoiceControllerClient
from nora.infra.voice.hub import VoiceControllerHub
from nora.obs.metrics import Metrics
from nora.platform.bridged import is_bridge
from nora.platform.discord.adapter import DiscordAdapter
from nora.platform.discord.bridge_control import (
    BridgeDiscordPresence,
    BridgeMusicTool,
    BridgeVoicePresence,
)
from nora.platform.discord.music_manager import MusicPlayerManager
from nora.platform.discord.music_tool_bridge import DiscordMusicToolBridge
from nora.voice.adapters.player import controller_events
from nora.voice.adapters.tools import build as _build
from nora.voice.adapters.utterances import woken_utterance_operations
from nora.web.v1 import OperationRoute

"""Compose this area's tool adapters from shared dependencies."""


def tool_specs(deps):
    return _build(deps)


log = logging.getLogger("nora.app.composition")


@dataclass(frozen=True)
class SpeechWiring:
    discord_token: Any
    music_manager: Any
    voice_hub: Any


def speech(_discord_bridge, allowlist, cfg, engine, metrics) -> SpeechWiring:

    # Resolved here, not inside AdapterRegistry — the same convention every other `*_env`
    # secret (the LLM key, the route key) follows: composition.py reads the environment once
    # and hands the already-resolved value to whatever constructs the client that needs it.
    discord_token = cfg.credentials.get(cfg.platforms.discord.token_env, "")
    effects = memory.EffectRecorder(memory.wire.act_envelope(engine))
    # Discord allows one voice connection per bot token per guild. Configure a controller per guild
    # even when endpoints coincide.
    voice_hub: VoiceControllerHub | None = None
    if cfg.speech.tts.sidecars and not _discord_bridge:
        credential = cfg.credentials.get(cfg.speech.tts.controller_credential_env, "")
        if not credential:
            log.error("%s is not set: every voice controller will refuse Nora",
                      cfg.speech.tts.controller_credential_env)
        # In bridge mode the standalone bridge owns sidecar mappings and receives forwarded voice
        # work.
        voice_hub = VoiceControllerHub(
            {
                guild_id: VoiceControllerClient(endpoint, credential, effects=effects)
                for guild_id, endpoint in cfg.speech.tts.sidecars_by_guild.items()
            }
        )
    # The music manager keeps strong task references, so ensure_future is safe before
    # BackgroundTasks exists.
    music_manager = (
        MusicPlayerManager(
            queue_store=SqlMusicQueueStore(engine, effects=effects),
            session_store=SqlMusicSessionStore(engine),
            track_source=YtDlpSource(),
            idle_timeout_seconds=cfg.music.idle_timeout_seconds,
            spawn=asyncio.ensure_future,
            autoplay_enabled=cfg.music.autoplay_enabled,
            autoplay_prewarm_seconds=cfg.music.autoplay_prewarm_seconds,
            playback_probe=voice_hub.expected_playback_id if voice_hub is not None else None,
            # The liveness watch: without it nora asks the controller for status exactly twice in
            # her life (boot, and after a version conflict) and otherwise believes a track is
            # playing until an event says otherwise — which a wedged controller never sends.
            read_playback=voice_hub.read_playback if voice_hub is not None else None,
            metrics=metrics,
            generation_probe=voice_hub.generation_for if voice_hub is not None else None,
            drop_voice_session=voice_hub.drop if voice_hub is not None else None,
            exit_voice_session=voice_hub.exit if voice_hub is not None else None,
            room_probe=voice_hub.channel_for if voice_hub is not None else None,
        )
        if cfg.music.enabled and not _discord_bridge
        # Bridge mode: the standalone bridge owns THE manager (`entry.py`
        # builds it over the same SQL stores); the app's music surface is
        # the `BridgeMusicTool` proxy, so no second mutation path exists.
        else None
    )
    # Flag voice-enabled rooms without a guild controller because failed joins otherwise produce no
    # utterances or explanation.
    _joinable = voice_hub.guild_ids if voice_hub is not None else frozenset()
    for _convo in allowlist.rooms():
        if not _convo.voice or _discord_bridge:
            # Bridge mode: the join allow-list lives on the bridge; the
            # app's read of it is `BridgeDiscordAdapter.send`, and this
            # warning's premise ("the app has no controller") is false.
            continue
        _guild = _convo.primary_id.partition("/")[0]
        if _guild not in _joinable:
            log.warning(
                "policy.toml marks %s (guild %s) `voice = true`, but no "
                "audio-controller is configured for that guild in "
                "[speech.tts] sidecars — nothing can join it, so no spoken "
                "utterance will ever be recorded there",
                _convo.label or _convo.primary_id,
                _guild,
            )
    if music_manager is not None and voice_hub is None:
        log.warning(
            "[music] enabled but [speech.tts] sidecars is empty — no "
            "audio-controller is wired for any guild, so every /music join "
            "will fail closed (the join-failed reply); music stays silent "
            "until a guild is mapped to its controller"
        )
    return SpeechWiring(
        discord_token=discord_token, music_manager=music_manager, voice_hub=voice_hub
    )


@dataclass(frozen=True)
class SpeakerWiring:
    speaker: Any


def speaker(cfg, doctrine_store, metrics, *, cloud_credentials: Any = None) -> SpeakerWiring:

    speaker: Speaker | None = None
    if cfg.speech.tts.enabled:
        if cfg.speech.tts.provider == "vertex":
            from nora.infra.google.cloud_auth import load_google_cloud_credentials
            from nora.infra.tts_vertex import VertexTtsSpeaker

            gcp_cfg = cfg.google_cloud
            cloud_creds = (
                cloud_credentials
                if cloud_credentials is not None
                else load_google_cloud_credentials(
                    gcp_cfg, cfg.credentials, feature="[speech.tts]",
                )
            )
            if cloud_creds is not None:
                v_cfg = cfg.speech.tts.vertex
                # Never pass MiniMax pause/interjection markup to Gemini-TTS;
                # when formatting is enabled, strip emoji/markdown only.
                vertex_formatter = (
                    _NormaliseOnly() if cfg.speech.tts.format.mode != "off" else None
                )
                speaker = VertexTtsSpeaker(
                    credentials=cloud_creds,
                    voice=cfg.speech.tts.voice or "Aoede",
                    model=v_cfg.model,
                    location=v_cfg.location or gcp_cfg.location,
                    language_code=v_cfg.language_code,
                    timeout_seconds=v_cfg.timeout_seconds,
                    formatter=vertex_formatter,
                )
            elif not cfg.credentials.get(gcp_cfg.credentials_env, ""):
                log.warning(
                    "[speech.tts] provider='vertex' enabled but %s is unset — "
                    "no speaker is wired; voice answers stay text-only",
                    gcp_cfg.credentials_env,
                )
        else:
            tts_key = cfg.credentials.get(cfg.speech.tts.api_key_env, "")
            if cfg.speech.tts.provider == "minimax_cn" and tts_key:
                from nora.infra.tts import MiniMaxTtsSpeaker

                speaker = MiniMaxTtsSpeaker(
                    api_key=tts_key,
                    voice=cfg.speech.tts.voice or "Cantonese_CuteGirl",
                    speed=cfg.speech.tts.speed,
                    pitch=cfg.speech.tts.pitch,
                    vol=cfg.speech.tts.vol,
                    emotion=cfg.speech.tts.emotion or None,
                    text_normalization=cfg.speech.tts.text_normalization,
                    pronunciation=tuple(cfg.speech.tts.pronunciation),
                    formatter=_speech_formatter(cfg, doctrine_store, metrics),
                )
            else:
                log.warning(
                    "[speech.tts] enabled but provider=%r or the variable its api_key_env "
                    "names is unset — no speaker is wired; voice answers stay text-only",
                    cfg.speech.tts.provider,
                )
    return SpeakerWiring(speaker=speaker)


@dataclass(frozen=True)
class RoomsWiring:
    resolve_music_channel: Any
    voice_events: Any
    voice_guild_ids: Any


def rooms(_discord_bridge, allowlist, music_manager, voice_hub, *, records) -> RoomsWiring:
    # The join allow-list IS the set of guilds a controller exists for — one
    # source of truth, so the gate and the client map can never disagree.
    voice_guild_ids = voice_hub.guild_ids if voice_hub is not None else frozenset()
    # With a bridge the controllers report to it: there is no session here to move on.
    voice_events = (
        controller_events(music_manager, voice_hub, records=records, source="voice")
        if voice_hub is not None else None
    )
    # Announcement destinations belong to room policy because they concern its members. The
    # destination channel need not be a room.
    resolve_music_channel = _music_channel_of(allowlist)
    # Warn about unreachable announcement destinations. Sidecar configuration gates playback
    # independently of room policy.
    for convo in allowlist.rooms():
        if convo.music_channel is None or _discord_bridge:
            # Bridge mode: `[speech.tts] sidecars` maps on the BRIDGE, not
            # here — `voice_guild_ids` is empty by design and this warning
            # would announce a dead channel that is not dead.
            continue
        music_guild, _, _ = convo.primary_id.partition("/")
        if music_guild not in voice_guild_ids:
            log.warning(
                "%s names music_channel %s but guild %s has no audio-controller "
                "in [speech.tts] sidecars — music cannot play there, so the "
                "channel will never be announced into",
                convo.label or convo.primary_id,
                convo.music_channel,
                music_guild,
            )
    return RoomsWiring(
        resolve_music_channel=resolve_music_channel,
        voice_events=voice_events,
        voice_guild_ids=voice_guild_ids,
    )


def woken(
    cfg: Any, store: SqlBridgeStore, hand_on: Callable[[NormalizedMessage], Awaitable[None]],
    room_of: Callable[[str], str | None],
) -> OperationRoute:
    """What the wake gate heard: taken in as the work of the bridge's own messages is, or handed
    on here where Nora hears Discord herself and runs no such work for it."""
    bridged = is_bridge(cfg.platforms.discord)
    return woken_utterance_operations(
        record=(functools.partial(record_intake_event, store) if bridged
                else functools.partial(hand_on_once, store, hand_on=hand_on)),
        find=store.event_by_alias, room_of=room_of,
        account_key=cfg.platforms.discord.account_key if bridged else "direct")


@dataclass(frozen=True)
class PlatformsWiring:
    discord_presence: Any
    music_bridge: Any
    voice_presence: Any


def platforms(
    _discord_bridge,
    cfg,
    discord_control,
    music_manager,
    registry,
    resolve_music_channel,
    voice_guild_ids,
    voice_hub,
) -> PlatformsWiring:
    # Music tools need both the Discord adapter and a music manager. Disabling music leaves the
    # manager unset.
    music_bridge: DiscordMusicToolBridge | BridgeMusicTool | None = None
    if _discord_bridge and "discord" in registry:
        # Bridge mode: the app holds NO manager. What is asked of the player goes to the bridge,
        # which has the one manager and sees who is in a voice room.
        if cfg.music.enabled and discord_control is not None:
            music_bridge = BridgeMusicTool(control=discord_control)
    elif music_manager is not None and "discord" in registry:
        discord_adapter = registry.get("discord")
        # The same defensive narrowing `signal_adapter` above needs, for the identical reason:
        # `AdapterRegistry.get` returns the port type, and the bridge needs
        # `DiscordAdapter.current_client()`, which the port does not declare.
        if isinstance(discord_adapter, DiscordAdapter):
            music_bridge = DiscordMusicToolBridge(
                adapter=discord_adapter,
                manager=music_manager,
                hub=voice_hub,
                voice_guild_ids=voice_guild_ids,
                resolve_music_channel=resolve_music_channel,
                command_acts=discord_adapter.command_acts,
            )
        else:
            log.error(
                "internal error: registry's 'discord' entry is not a DiscordAdapter "
                "— music agent tools stay unavailable"
            )
    # Voice membership uses the Discord client's live cache and default intents, requiring no online
    # key.
    voice_presence: VoicePresenceSource | None = None
    # Status and rich presence use the live Discord presences intent independently of voice
    # membership and online configuration.
    discord_presence: DiscordPresenceSource | None = None
    if "discord" in registry:
        discord_adapter = registry.get("discord")
        if _discord_bridge and discord_control is not None:
            # Bridge mode: both are asked of the bridge — a dead
            # bridge answers `unavailable`, never a stale live-cache read.
            voice_presence = BridgeVoicePresence(control=discord_control)
            discord_presence = BridgeDiscordPresence(control=discord_control)
        elif isinstance(discord_adapter, DiscordAdapter):
            from nora.platform.discord.discord_presence import DiscordPresence
            from nora.platform.discord.voice_presence import DiscordVoicePresence

            voice_presence = DiscordVoicePresence(adapter=discord_adapter)
            discord_presence = DiscordPresence(adapter=discord_adapter)
        else:
            log.error(
                "internal error: registry's 'discord' entry is not a DiscordAdapter "
                "— activity_read's Discord arms stay unavailable"
            )
    return PlatformsWiring(
        discord_presence=discord_presence, music_bridge=music_bridge, voice_presence=voice_presence
    )


def _speech_formatter(
    cfg: Any,
    prompts: DoctrineStore,
    metrics: Metrics,
) -> SpeechTextFormatter | None:
    """`[speech.tts.format]`'s formatter, or None."""
    fmt = cfg.speech.tts.format
    if fmt.mode == "off":
        return None
    if fmt.mode == "normalise":
        return _NormaliseOnly()
    from nora.agent.speech_format import SpeechFormatter
    from nora.config_models import provider_for

    provider = provider_for(cfg, "speech_format")
    return SpeechFormatter(
        client=_AgentCompletionClient(
            base_url=cfg.endpoint("speech_format")[0],
            api_key=cfg.endpoint("speech_format")[1],
            max_tokens=fmt.max_tokens,
            temperature=0.0,
            model=cfg.endpoint("speech_format", fmt.model or cfg.llm.model)[2],
            # The client's own bound sits above the formatter's so the
            # formatter's `wait_for` is the one that fires and is counted.
            timeout_seconds=fmt.timeout_seconds + 1.0,
            reasoning_effort=_reasoning_effort(
                fmt.reasoning_effort or cfg.llm.reasoning_effort,
                source="[speech.tts.format] reasoning_effort",
            ),
            agent_name="speech-format",
            default_headers=provider.headers if provider else None,
            session_header=provider.session_header if provider else "",
        ),
        prompts=prompts,
        metrics=metrics,
        timeout_seconds=fmt.timeout_seconds,
        min_chars=fmt.min_chars,
        max_chars=fmt.max_chars,
    )
