from __future__ import annotations

import functools
import importlib
import logging
from collections.abc import Callable, Mapping, Sequence, Set
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import nora.memory as memory
from nora.agent.room import Room
from nora.agent.whereis import Circle, check_disclosure_invariant
from nora.app.bridge_endpoints import bridge_endpoint, shared_by_bridges, unknown_to_bridges
from nora.app.composition_helpers import _presence_reader
from nora.app.startup import StartupError
from nora.domain.live import LiveSet
from nora.domain.ports import ChannelDirectory, EngagePolicy, PlatformAdapter, RosterSource
from nora.ingest.policy import (
    CompositePolicy,
    MentionPolicy,
    ReplyToNoraPolicy,
    TriggerTextPolicy,
    VoiceNotePolicy,
    VoiceWakePolicy,
)
from nora.obs.metrics import Metrics
from nora.persons import DIRECT_PLATFORMS, Persons
from nora.platform.bridge.client import BridgeAdapter, BridgeRoster
from nora.platform.bridged import bridge_platforms
from nora.platform.discord.adapter import DiscordAdapter
from nora.platform.discord.bridge_control import (
    BridgeChannelDirectory,
    BridgeControlClient,
)
from nora.platform.discord.channels import ClientChannelDirectory
from nora.platform.discord.command_acts import DiscordCommandActs
from nora.platform.registry import AdapterRegistry, AdapterRegistryError
from nora.platform.signal.adapter import SignalAdapter
from nora.platform.signal.roster import SignalRoster
from nora.policy import Policy

"""Platform and channel wiring steps for the composition root."""


async def _presence_preflight(
    allowlist: Policy, rosters: Mapping[str, RosterSource], persons: Persons,
    circles: Sequence[Circle], metrics: Metrics, self_ids: Set[str] = frozenset(),
    access: Any = None,
) -> None:
    """Check audience disclosure at startup for rooms with readable rosters."""
    cure = "identity.toml names them (`nora persons pending`)"
    if access is not None and not access.is_file_backend:
        cure = "the identity service has registered them"
        try:
            circles = [Circle(circle_id, people)
                       for circle_id, people in (await access.current_circles()).items()]
        except Exception as exc:  # noqa: BLE001 — the per-call guard refuses what is unread
            log.warning("presence pre-flight: circles unread (%s); none is checked against a room",
                        type(exc).__name__)
    for conv in allowlist.rooms():
        # Every platform that HAS a roster, not just Signal. Skipping a platform here does not
        # make it safe — the authoritative check is per-call in `Whereis.locate` — but the gauge
        # and the operator's boot-time warning would silently cover only part of the rooms.
        roster_source = rosters.get(conv.platform)
        if roster_source is None:
            continue
        try:
            view = None
            # `ids` is the id plus its aliases; the first readable one is the room.
            for conversation_id in sorted(conv.ids):
                candidate = await Room(
                    platform=conv.platform,
                    conversation_id=conversation_id,
                    roster_source=roster_source,
                    persons=persons,
                    access=access,
                    self_ids=self_ids,
                ).members()
                if candidate.available:
                    view = candidate
                    break
            if view is None:
                log.warning(
                    "presence pre-flight: roster unreadable for %s conversation "
                    "%r (%s) — subset invariant unverified there; whereis's "
                    "per-call guard still refuses anything unverifiable",
                    conv.platform,
                    conv.label or conv.primary_id,
                    conv.primary_id,
                )
                continue
            if view.unnamed:
                log.warning(
                    "presence pre-flight: %d unmapped account(s) in %s "
                    "conversation %r (%s) — whereis refuses there until "
                    "%s",
                    view.unnamed,
                    conv.platform,
                    conv.label or conv.primary_id,
                    conv.primary_id,
                    cure,
                )
            if conv.location:
                # Skip trusted rooms because their deliberate subset exemption would raise a
                # permanent false alarm.
                log.info(
                    "presence pre-flight: %s conversation %r is location-trusted "
                    "(DEC-74) — the circle-subset invariant is intentionally "
                    "skipped here",
                    conv.platform,
                    conv.label or conv.primary_id,
                )
                continue
            group_person_ids = frozenset(p.person_id for p in view.people)
            for circle in circles:
                check_disclosure_invariant(
                    circle=circle,
                    group_person_ids=group_person_ids,
                    metrics=metrics,
                    # WHICH room, so the gauge is per-conversation: circle alone would be last-wr…
                    # across every allowlisted room, and a failing room could be overwritten by a…
                    # one and the alarm lost.
                    platform=conv.platform,
                    conversation=conv.primary_id or "",
                )
        except Exception:
            log.exception("presence pre-flight failed for a policy conversation")


log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ChannelsWiring:
    _discord_bridge: Any
    channel_directory: Any
    discord_box: Any
    discord_control: Any


def channels(cfg: Any, reload_files: Any)-> ChannelsWiring:

    discord_box: dict[str, Any] = {}
    # Build only proxies because the bridge owns the Gateway, player, voice hub and callbacks.
    _discord_bridge = (
        cfg.platforms.discord.enabled
        and getattr(cfg.platforms.discord, "mode", "direct") == "bridge"
    )
    discord_control: BridgeControlClient | None = (
        BridgeControlClient(
            bridge_endpoint(cfg, "discord"),
            voice_token=cfg.credentials.get(cfg.bridges.token_env, ""),
        )
        if _discord_bridge
        else None
    )
    channel_directory: ChannelDirectory
    if discord_control is not None:
        # `guild_ids` reads the LIVE policy each refresh — a reloaded file
        # that names a new server entry starts enumerating it on the next
        # pass. `reload_files` binds below; the callable is lazy by design.
        channel_directory = BridgeChannelDirectory(
            control=discord_control,
            guild_ids=lambda: {c.guild for c in reload_files().policy.conversations if c.guild},
        )
    else:
        channel_directory = ClientChannelDirectory(
            lambda: (
                a.current_client()
                if isinstance(a := discord_box.get("adapter"), DiscordAdapter)
                else None
            )
        )
    return ChannelsWiring(
        _discord_bridge=_discord_bridge,
        channel_directory=channel_directory,
        discord_box=discord_box,
        discord_control=discord_control,
    )


def signal_link_delivery(cfg: Any, envelope: Any, *, live: Callable[[], bool]) -> Any:
    signal = cfg.platforms.signal
    if (cfg.identity.backend != "managed" or not signal.enabled
            or getattr(signal, "mode", "direct") != "direct"):
        return None
    from nora.platform.signal.consent import SignalLinkDelivery

    return SignalLinkDelivery(signal.base_url, envelope=envelope, live=live)


def signal_link_consent(services: Any, delivery: Any) -> Any:
    """Bind the private consent parser to the account the daemon actually serves."""
    if delivery is None:
        return None
    from nora.platform.signal.consent import SignalLinkConsent

    holder = importlib.import_module("nora.people").wire.holder_links(services)

    def build(account: str) -> Any:
        return SignalLinkConsent(
            own_account=account,
            decide=holder.decide_from_transport,
            delivery=delivery,
        ).dispatch

    return build


@dataclass(frozen=True)
class AdaptersWiring:
    account: Any
    adapter: Any
    registry: Any


async def adapters(
    cfg: Any, discord_box: Any, discord_token: Any, metrics: Any,
    music_manager: Any, persons: Any, resolve_music_channel: Any, speaker: Any,
    summons_inbox: Any, voice_guild_ids: Any, voice_hub: Any, engine: Any,
    owner: Any = None, signal_consent: Any = None, access: Any = None, loops: bool = True,
) -> AdaptersWiring:
    # Bridge misconfiguration (no bearer, no Redis URL) is refused before any
    # adapter exists: a retry cannot cure it, so it never reaches the registry,
    # where an identity failure only degrades one platform (platform-liveness.md).
    bridged = bridge_platforms(cfg.platforms)
    if bridged:
        missing = unknown_to_bridges(cfg, bridged)
        if "discord" in bridged and not cfg.credentials.get(cfg.bridges.token_env, ""):
            missing.append(cfg.bridges.token_env)
        if missing:
            raise StartupError(
                f"bridge mode is enabled for {bridged} but {', '.join(missing)} is not set — "
                "refusing to start with bridges that cannot tell who is asking"
            )
        if shared := shared_by_bridges(cfg):
            raise StartupError(f"{', '.join(shared)} hold one credential: each bridge needs its "
                               "own, as `nora auth service` prints one")
        if loops and not cfg.credentials.get(cfg.bridges.redis_url_env, ""):
            raise StartupError(
                f"bridge mode is enabled for {bridged} but "
                f"${cfg.bridges.redis_url_env} (bridges.redis_url_env) is not "
                "set — refusing to start deaf"
            )
    scope = engine.get_execution_options()["item_registration"].scope
    try:
        registry = await AdapterRegistry.from_config(
            cfg.platforms,
            metrics=metrics,
            discord_token=discord_token,
            music_manager=music_manager,
            discord_speaker=speaker,
            voice_hub=voice_hub,
            voice_guild_ids=voice_guild_ids,
            resolve_music_channel=resolve_music_channel,
            discord_command_acts=DiscordCommandActs(
                memory.wire.act_envelope(engine),
                lambda room: scope.room_unit("discord", room),
                lambda account: scope.person_id("discord", account),
            ),
            discord_control_effects=memory.EffectRecorder(memory.wire.act_envelope(engine)),
            instagram_summons=summons_inbox,
            bridge_token=cfg.credentials.get(cfg.bridges.token_env, ""),
            bridge_credentials={
                name: bridge_endpoint(cfg, name).token for name in bridged},
            owner=owner,
            # A 1:1 message goes only to somebody the identity backend knows;
            # the senders refuse the rest. `dm_gates` is the managed backend's
            # live per-send version of this set, never a file snapshot.
            dm_recipients={
                p: LiveSet(functools.partial(persons.direct_addresses, p)) for p in DIRECT_PLATFORMS
            },
            # Private link consent, offered each raw envelope before the
            # room parser would drop it — `None` unless the deployment can
            # carry consent (see `signal_link_consent`).
            signal_consent=signal_consent,
            dm_gates=(
                {
                    p: functools.partial(access.dm_address_allowed, p)
                    for p in DIRECT_PLATFORMS
                }
                if access is not None and not access.is_file_backend
                else None
            ),
        )
    except AdapterRegistryError as exc:
        raise StartupError(str(exc)) from exc
    # The directory's adapter, now that one exists — see the declaration by
    # `reload_files` above. `registry.get` answers the port type, so the
    # getter's isinstance check is also the narrowing.
    discord_box["adapter"] = registry.adapters.get("discord")
    if not loops:
        return AdaptersWiring(account=None, adapter=None, registry=registry)
    if "signal" not in registry:
        # The rest of this function (the engagement pipeline, delivery) has no code path that
        # runs without an adapter — a disabled Signal with nothing else enabled is not a valid
        # startup state, even though AdapterRegistry itself tolerates zero enabled platforms.
        raise StartupError("no platform adapter is enabled (platforms.signal.enabled = false)")
    signal_adapter = registry.get("signal")
    # Narrow the registry port for Signal-specific wiring.
    if not isinstance(signal_adapter, (SignalAdapter, BridgeAdapter)):
        raise StartupError("internal error: registry's 'signal' entry is not a SignalAdapter")
    adapter = signal_adapter
    # Use static checks because runtime protocols check names without validating signatures.
    _adapter_satisfies_platform_adapter: PlatformAdapter = adapter
    # `None` while Signal is degraded: her Signal account is unknown until the
    # registry's recovery promotes it, and no placeholder is ever invented.
    signal_identity = registry.identities.get("signal")
    account = signal_identity.primary if signal_identity is not None else None
    return AdaptersWiring(account=account, adapter=adapter, registry=registry)


@dataclass(frozen=True)
class PoliciesWiring:
    policy: Any
    presence_reader: Any
    rosters: Any


def policies(
    allowlist: Any, cfg: Any, discord_control: Any, discord_token: Any,
    registry: Any, engine: Any = None, metrics: Any = None, *,
    record: bool = False, as_of: Callable[[], datetime] | None = None,
) -> PoliciesWiring:
    """`as_of` is the clock of a past-time subject: its rooms' members are the
    ones recorded by then. Otherwise `record` records every live read."""


    # First match wins, with deterministic text first. Share self-tag aliases across platforms
    # because structured mentions can appear as object placeholders.
    self_aliases = registry.self_aliases()
    # Disabling trigger phrases still admits structured mentions and replies.
    engage_policies: list[EngagePolicy] = []
    if cfg.engagement.trigger.enabled:
        engage_policies.append(TriggerTextPolicy(cfg.engagement.trigger.text))
    engage_policies.append(MentionPolicy(self_aliases))
    engage_policies.append(ReplyToNoraPolicy(self_aliases))
    # Any voice note engages her, independent of trigger text — the transcription is
    # conversation content in the body by the time the gate runs. Last so the deterministic
    # text paths keep their reasons, but it fires on any note regardless.
    engage_policies.append(VoiceNotePolicy())
    # A voice-wake transcript already carries explicit intent and needs no second text trigger.
    engage_policies.append(VoiceWakePolicy())
    policy = CompositePolicy(tuple(engage_policies))
    # Build roster readers before presence because room tools obtain member counts through the
    # directory.
    rosters: dict[str, RosterSource] = {}
    if "signal" in registry:
        rosters["signal"] = (
            BridgeRoster("signal", bridge_endpoint(cfg, "signal"))
            if cfg.platforms.signal.mode == "bridge"
            else SignalRoster(
                base_url=cfg.platforms.signal.base_url, account=cfg.platforms.signal.account
            )
        )
    if "whatsapp" in registry:
        rosters["whatsapp"] = BridgeRoster("whatsapp", bridge_endpoint(cfg, "whatsapp"))
    if "discord" in registry:
        if discord_control is not None:
            # The app holds no Discord client for a live answer.
            rosters["discord"] = BridgeRoster("discord", bridge_endpoint(cfg, "discord"))
        else:
            from nora.platform.discord.roster import DiscordRoster

            rosters["discord"] = DiscordRoster(discord_token)
    if "instagram" in registry:
        # Build even for degraded Instagram sessions because authentication can recover without
        # restart.
        from nora.platform.instagram.roster import InstagramRoster

        rosters["instagram"] = (
            BridgeRoster("instagram", bridge_endpoint(cfg, "instagram"))
            if cfg.platforms.instagram.mode == "bridge"
            else InstagramRoster(cfg.platforms.instagram.base_url))
    if "telegram" in registry:
        # A bot cannot list a group's members: a group's roster is unavailable, never smaller.
        from nora.platform.telegram.roster import TelegramRoster

        rosters["telegram"] = TelegramRoster(
            BridgeRoster("telegram", bridge_endpoint(cfg, "telegram")))
    if as_of is not None:
        from nora.app.audience import RecordedRosterAt

        rosters = {platform: RecordedRosterAt(engine, platform, as_of) for platform in rosters}
    elif record:
        # Each membership a read sees is recorded on change, so presence can
        # be read through the roster of a past time (`nora.app.audience`).
        from nora.app.audience import record_rosters
        from nora.app.room_names import NamingRoster
        from nora.infra.sql.room_names import SqlRoomNames
        from nora.infra.sql.room_roster import SqlRoomRosterStore

        names = SqlRoomNames(engine)
        rosters = {name: NamingRoster(source, store=names) for name, source in rosters.items()}
        rosters = record_rosters(rosters, store=SqlRoomRosterStore(engine), metrics=metrics)
    # Share current policy and adapters across presence, ingest, tag and fire paths.
    presence_reader = _presence_reader(cfg, allowlist, registry, rosters)
    return PoliciesWiring(policy=policy, presence_reader=presence_reader, rosters=rosters)


@dataclass(frozen=True)
class PresencePreflightWiring:
    pass


def presence_preflight(
    allowlist: Any, background: Any, content_checks: Any, metrics: Any,
    persons: Any, presence_circles: Any, presence_store: Any, registry: Any,
    rosters: Any, access: Any = None,
) -> PresencePreflightWiring:
    if presence_store is not None and content_checks:
        # Check in the background because an unavailable roster must not block startup. Per-call
        # checks remain authoritative.
        background.spawn(
            _presence_preflight(
                allowlist=allowlist,
                rosters=rosters,
                persons=persons,
                circles=presence_circles,
                metrics=metrics,
                access=access,
                # Exclude Nora's own aliases so she cannot appear as an unknown audience member.
                self_ids=registry.self_aliases(),
            )
        )
    return PresencePreflightWiring()
