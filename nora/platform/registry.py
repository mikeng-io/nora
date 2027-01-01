"""Build enabled platforms from one table. Refuse misconfiguration at startup but recover degraded
platforms independently. Register identity before clearing degradation and opening inbound traffic
so self events cannot slip through. Never reads or writes identity.toml: Nora's own identity comes
from each platform."""

from __future__ import annotations

import asyncio
import functools
import logging
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping, Set
from dataclasses import dataclass, field
from typing import Any

from nora.domain.live import LiveSet
from nora.domain.platform_state import PLATFORM_STATES, PlatformState
from nora.domain.ports import MediaSource, PlatformAdapter, PlatformIdentity
from nora.infra.voice.hub import VoiceControllerHub
from nora.memory import EffectRecorder
from nora.platform.bridge.client import (
    BridgeAccountGoneError,
    BridgeAdapter,
    BridgeEndpoint,
    BridgeNotSetUpError,
    BridgeUnavailableError,
    bridge_not_ready,
)
from nora.platform.bridged import is_bridge
from nora.platform.discord.adapter import DiscordAdapter
from nora.platform.discord.bridge_control import (
    BridgeControlClient,
    BridgeDiscordAdapter,
)
from nora.platform.discord.command_acts import DiscordCommandActs
from nora.platform.discord.music_manager import MusicPlayerManager
from nora.platform.discord.music_notify import ResolveMusicChannel, no_music_channel
from nora.platform.signal.account import AccountError, derive_account
from nora.platform.signal.adapter import SignalAdapter
from nora.platform.signal.self_id import MetricsSink

log = logging.getLogger("nora.platform.registry")


class AdapterRegistryError(Exception):
    """An enabled platform is MISCONFIGURED: it could not be built, or its
    identity read refused Nora's credentials. Fatal — the caller refuses to
    start. (An identity that is merely unavailable degrades instead.)"""


# Wait within a deadline because simultaneous restarts can reach the bridge before login completes.
_BRIDGE_IDENTITY_WAIT_SECONDS = 60.0
# Short, because a function on AWS starts for each quiet room's first message and waits this out.
_BRIDGE_IDENTITY_INTERVAL_SECONDS = 0.25


async def _resolve_bridge_identity(
    adapter: PlatformAdapter,
    *,
    sleep: Callable[[float], Awaitable[None]],
    clock: Callable[[], float],
) -> PlatformIdentity:
    """Retry only bridge startup responses; nothing starts or is accepted past the deadline."""
    deadline = clock() + _BRIDGE_IDENTITY_WAIT_SECONDS
    waited = False
    while True:
        remaining = deadline - clock()
        if remaining <= 0:
            log.warning(
                "%s bridge identity still unavailable after %.0fs",
                adapter.platform, _BRIDGE_IDENTITY_WAIT_SECONDS)
            raise BridgeUnavailableError(
                "its account stayed unavailable through the whole identity wait")
        try:
            identity = await asyncio.wait_for(
                adapter.resolve_identity(), timeout=remaining)
        except Exception as exc:
            if not bridge_not_ready(exc):
                raise
            if clock() >= deadline:
                log.warning(
                    "%s bridge identity still unavailable after %.0fs",
                    adapter.platform, _BRIDGE_IDENTITY_WAIT_SECONDS)
                raise
            if not waited:
                waited = True
                log.info(
                    "%s bridge is up but its identity is not ready yet — "
                    "waiting up to %.0fs",
                    adapter.platform, _BRIDGE_IDENTITY_WAIT_SECONDS)
            await sleep(min(_BRIDGE_IDENTITY_INTERVAL_SECONDS,
                            deadline - clock()))
            continue
        if clock() >= deadline:
            log.warning(
                "%s bridge identity still unavailable after %.0fs",
                adapter.platform, _BRIDGE_IDENTITY_WAIT_SECONDS)
            raise BridgeUnavailableError(
                "it told its account only after the identity wait bound")
        if waited:
            log.info("%s bridge identity resolved after waiting",
                     adapter.platform)
        return identity


@dataclass(frozen=True)
class BuildContext:
    """Everything a platform builder may need, threaded from `from_config`'s
    keywords — one value, so a new platform's builder takes the same single
    argument every other one does."""

    metrics: MetricsSink
    discord_token: str = ""
    music_manager: MusicPlayerManager | None = None
    discord_speaker: Any = None
    voice_hub: VoiceControllerHub | None = None
    voice_guild_ids: frozenset[str] = frozenset()
    resolve_music_channel: ResolveMusicChannel = no_music_channel
    discord_command_acts: DiscordCommandActs | None = None
    discord_control_effects: EffectRecorder | None = None
    dm_recipients: Mapping[str, Set[str]] = field(default_factory=dict)
    dm_gates: Mapping[str, Callable[[str], Awaitable[bool]]] = field(default_factory=dict)
    signal_consent: Callable[
        [str], Callable[[dict], Awaitable[bool]] | None
    ] | None = None
    #: What each platform's bridge knows Nora by.
    bridge_credentials: Mapping[str, str] = field(default_factory=dict)
    #: Whether Nora's record says a platform was ever up.
    was_up: Callable[[str], Awaitable[bool]] | None = None

    def record_of(self, platform: str) -> Callable[[], Awaitable[bool]] | None:
        return None if self.was_up is None else functools.partial(self.was_up, platform)

    def bridge(self, platform: str, cfg: Any) -> BridgeEndpoint:
        return BridgeEndpoint(cfg.base_url, self.bridge_credentials.get(platform, ""))


@dataclass(frozen=True)
class Built:
    """A builder's answer: the adapter, and whether it is bridge-backed (a
    bridge gets the bounded startup identity wait)."""

    adapter: Any
    bridge: bool


Builder = Callable[[Any, BuildContext], Awaitable[Built]]


async def _build_signal(cfg: Any, ctx: BuildContext) -> Built:
    if is_bridge(cfg):
        # The standalone signal-bridge holds the daemon; `account` is the
        # wire's account_key — no derive_account against signal-cli.
        return Built(BridgeAdapter(
            "signal", ctx.bridge("signal", cfg),
            dm_recipients=ctx.dm_recipients.get("signal", frozenset()),
            dm_gate=ctx.dm_gates.get("signal"), was_up=ctx.record_of("signal")), bridge=True)
    try:
        account = await derive_account(cfg.base_url, override=cfg.account)
    except AccountError as exc:
        # Misconfiguration: the account cannot be derived from this daemon
        # (0.14.7 serves no accounts endpoint) — fatal, never degraded.
        raise AdapterRegistryError(f"signal account error: {exc}") from exc
    return Built(SignalAdapter(
        cfg.base_url, account, metrics=ctx.metrics,
        dm_recipients=ctx.dm_recipients.get("signal", frozenset()),
        # The private consent seam is bound to the DERIVED daemon account
        # (never the configured claim), so provenance the parser checks is
        # the account signal-cli actually serves.
        on_consent=(ctx.signal_consent(account) if ctx.signal_consent else None),
        dm_gate=ctx.dm_gates.get("signal"),
    ), bridge=False)


async def _build_discord(cfg: Any, ctx: BuildContext) -> Built:
    if is_bridge(cfg):
        # The standalone discord-bridge owns the Gateway, the music manager
        # and the voice-controller hub; the app holds only proxies.
        endpoint = ctx.bridge("discord", cfg)
        return Built(BridgeDiscordAdapter(
            delegate=BridgeAdapter("discord", endpoint, was_up=ctx.record_of("discord")),
            control=BridgeControlClient(endpoint, effects=ctx.discord_control_effects),
            speaker=ctx.discord_speaker), bridge=True)
    if not ctx.discord_token:
        raise AdapterRegistryError(
            f"discord is enabled but no token was resolved from "
            f"${cfg.token_env} — refusing to start with a platform that "
            "cannot authenticate"
        )
    return Built(DiscordAdapter(
        ctx.discord_token, music_manager=ctx.music_manager,
        speaker=ctx.discord_speaker, voice_hub=ctx.voice_hub,
        voice_guild_ids=ctx.voice_guild_ids,
        resolve_music_channel=ctx.resolve_music_channel, command_acts=ctx.discord_command_acts,
    ), bridge=False)


async def _build_whatsapp(cfg: Any, ctx: BuildContext) -> Built:
    return Built(BridgeAdapter(
        "whatsapp", ctx.bridge("whatsapp", cfg),
        dm_recipients=ctx.dm_recipients.get("whatsapp", frozenset()),
        dm_gate=ctx.dm_gates.get("whatsapp"), was_up=ctx.record_of("whatsapp")), bridge=True)


async def _build_instagram(cfg: Any, ctx: BuildContext) -> Built:
    return Built(BridgeAdapter(
        "instagram", ctx.bridge("instagram", cfg), was_up=ctx.record_of("instagram")), bridge=True)


async def _build_telegram(cfg: Any, ctx: BuildContext) -> Built:
    # Bridge only: the telegram-bridge is the bot's one reader and holds its token.
    return Built(BridgeAdapter(
        "telegram", ctx.bridge("telegram", cfg), was_up=ctx.record_of("telegram")), bridge=True)


@dataclass(frozen=True)
class PlatformEntry:
    """Pair each platform's configuration and metric name with its builder."""

    name: str
    build: Builder


#: Every platform Nora knows. Adding one is a config section, an adapter that
#: joins `DegradeLatch`, and a row here.
PLATFORMS: tuple[PlatformEntry, ...] = (
    PlatformEntry("signal", _build_signal),
    PlatformEntry("discord", _build_discord),
    PlatformEntry("whatsapp", _build_whatsapp),
    PlatformEntry("instagram", _build_instagram),
    PlatformEntry("telegram", _build_telegram),
)
PLATFORM_NAMES: tuple[str, ...] = tuple(e.name for e in PLATFORMS)


def _refused(exc: BaseException) -> bool:
    """A 401/403 to Nora's own credentials: misconfiguration, never degraded."""
    return getattr(exc, "status", None) in (401, 403)


# Bound each recovery attempt and cap exponential backoff.
RECOVERY_ATTEMPT_TIMEOUT_SECONDS = 10.0
RECOVERY_FIRST_BACKOFF_SECONDS = 5.0
RECOVERY_MAX_BACKOFF_SECONDS = 300.0
#: How soon a platform that waits to be set up is asked again: somebody may be setting it up.
SETUP_RECHECK_SECONDS = 15.0
#: The states a platform leaves once its identity resolves.
_UNRESOLVED: tuple[PlatformState, ...] = ("degraded", "not_set_up")


async def _resolve(
    adapter: Any, *, bridge: bool,
    sleep: Callable[[float], Awaitable[None]], clock: Callable[[], float],
) -> PlatformIdentity:
    if bridge:
        return await _resolve_bridge_identity(adapter, sleep=sleep, clock=clock)
    identity: PlatformIdentity = await adapter.resolve_identity()
    return identity


@dataclass
class AdapterRegistry:
    """Keep all enabled adapters but expose identities only after successful resolution."""

    adapters: dict[str, PlatformAdapter] = field(default_factory=dict)
    identities: dict[str, PlatformIdentity] = field(default_factory=dict)
    states: dict[str, PlatformState] = field(default_factory=dict)
    metrics: MetricsSink | None = None
    _bridged: dict[str, bool] = field(default_factory=dict, repr=False)
    _live: dict[str, asyncio.Event] = field(default_factory=dict, repr=False)
    _aliases: LiveSet[str] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        for name in self.adapters:
            self.states.setdefault(
                name, "live" if name in self.identities else "degraded")
        for name, state in self.states.items():
            event = self._live.setdefault(name, asyncio.Event())
            if state == "live":
                event.set()
        self._aliases = LiveSet(self._union_aliases)

    @classmethod
    async def from_config(
        cls,
        platforms: Any,
        *,
        metrics: MetricsSink,
        discord_token: str = "",
        music_manager: MusicPlayerManager | None = None,
        discord_speaker: Any = None,
        voice_hub: VoiceControllerHub | None = None,
        voice_guild_ids: frozenset[str] = frozenset(),
        resolve_music_channel: ResolveMusicChannel = no_music_channel,
        discord_command_acts: DiscordCommandActs | None = None,
        discord_control_effects: EffectRecorder | None = None,
        dm_recipients: Mapping[str, Set[str]] | None = None,
        signal_consent: Callable[
            [str], Callable[[dict], Awaitable[bool]] | None
        ] | None = None,
        dm_gates: Mapping[str, Callable[[str], Awaitable[bool]]] | None = None,
        bridge_credentials: Mapping[str, str] | None = None,
        was_up: Callable[[str], Awaitable[bool]] | None = None,
        owner: Any = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        table: tuple[PlatformEntry, ...] = PLATFORMS,
    ) -> AdapterRegistry:
        """Register ownership before awaiting identity so failure can unwind all acquired adapters.
        Reject setup errors and 401/403 at startup. A bridge that is not set up waits, and other
        identity failures degrade only that platform."""
        ctx = BuildContext(
            metrics=metrics, discord_token=discord_token,
            music_manager=music_manager, discord_speaker=discord_speaker,
            voice_hub=voice_hub, voice_guild_ids=voice_guild_ids,
            resolve_music_channel=resolve_music_channel,
            discord_command_acts=discord_command_acts,
            discord_control_effects=discord_control_effects,
            dm_recipients=dm_recipients or {}, dm_gates=dm_gates or {},
            signal_consent=signal_consent,
            bridge_credentials=bridge_credentials or {}, was_up=was_up,
        )
        adapters: dict[str, PlatformAdapter] = {}
        identities: dict[str, PlatformIdentity] = {}
        states: dict[str, PlatformState] = {}
        bridged: dict[str, bool] = {}

        for entry in table:
            section = getattr(platforms, entry.name, None)
            if section is None or not section.enabled:
                states[entry.name] = "disabled"
                continue
            built = await entry.build(section, ctx)
            adapter = built.adapter
            if owner is not None:
                close = getattr(adapter, "close", None)
                if close is not None:
                    owner.own_adapter(close)
            adapters[entry.name] = adapter
            bridged[entry.name] = built.bridge
            try:
                identity = await _resolve(
                    adapter, bridge=built.bridge, sleep=sleep, clock=clock)
            except BridgeNotSetUpError:
                adapter.await_setup()
                states[entry.name] = "not_set_up"
            except BridgeAccountGoneError as exc:
                adapter.lose_account(exc.reason)
                states[entry.name] = "degraded"
            except Exception as exc:
                kind = "bridge" if built.bridge else "adapter"
                if _refused(exc):
                    raise AdapterRegistryError(
                        f"{entry.name} {kind} refused Nora's credentials while "
                        f"resolving its identity: {exc}") from exc
                # Omit unresolved identities because placeholder aliases would distort self
                # filtering and mention admission.
                adapter.degrade(
                    f"{entry.name} {kind} could not resolve its own identity: "
                    f"{type(exc).__name__}: {exc}")
                states[entry.name] = "degraded"
            else:
                identities[entry.name] = identity
                states[entry.name] = "live"

        registry = cls(adapters=adapters, identities=identities, states=states,
                       metrics=metrics, _bridged=bridged)
        registry.publish_states()
        return registry

    # ---- liveness ----------------------------------------------------------

    def state_of(self, platform: str) -> PlatformState:
        return self.states.get(platform, "disabled")

    def is_live(self, platform: str) -> bool:
        return self.states.get(platform) == "live"

    def live_platforms(self) -> frozenset[str]:
        return frozenset(p for p, s in self.states.items() if s == "live")

    async def wait_live(self, platform: str) -> None:
        """Return once `platform` is live — the gate every inbound path
        (supervised listen, stream reader) awaits before its first read.
        Returns at once for a live platform."""
        await self._live.setdefault(platform, asyncio.Event()).wait()

    def publish_states(self) -> None:
        """`nora_platform_state{platform,state}`, one-hot over
        `PLATFORM_STATES`, for every platform the registry knows."""
        if self.metrics is None:
            return
        for platform, current in self.states.items():
            for state in PLATFORM_STATES:
                self.metrics.gauge("nora_platform_state",
                                   1.0 if state == current else 0.0,
                                   platform=platform, state=state)

    def promote(self, platform: str, identity: PlatformIdentity) -> None:
        """Register identity before clearing degradation and opening inbound traffic so self
        filtering is live for the first event."""
        self.identities[platform] = identity
        self.adapters[platform].promote()  # type: ignore[attr-defined]
        self.states[platform] = "live"
        self.publish_states()
        self._live.setdefault(platform, asyncio.Event()).set()
        log.warning("%s identity resolved — platform promoted to live", platform)

    def set_aside(self, platform: str) -> None:
        """Close one that somebody paused or disconnected. Its account stays known as Nora's own,
        for what she wrote there stays hers. `recover` opens it again."""
        self.adapters[platform].set_aside()  # type: ignore[attr-defined]
        self._live.setdefault(platform, asyncio.Event()).clear()
        self._set_state(platform, "not_set_up")

    async def recover(
        self, platform: str, *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        wait_for: Callable[..., Awaitable[Any]] = asyncio.wait_for,
    ) -> None:
        """Retry bounded attempts indefinitely with capped backoff. Keep retrying 401/403 at runtime
        so an operator credential repair can restore service. One that waits to be set up is asked
        at a steady pace."""
        adapter = self.adapters[platform]
        delay = RECOVERY_FIRST_BACKOFF_SECONDS
        while self.states.get(platform) in _UNRESOLVED:
            try:
                identity = await wait_for(
                    adapter.resolve_identity(),
                    timeout=RECOVERY_ATTEMPT_TIMEOUT_SECONDS)
            except asyncio.CancelledError:
                raise
            except BridgeNotSetUpError:
                if self.states[platform] != "not_set_up":
                    adapter.await_setup()  # type: ignore[attr-defined]
                    self._set_state(platform, "not_set_up")
                delay = RECOVERY_FIRST_BACKOFF_SECONDS
                await sleep(SETUP_RECHECK_SECONDS)
                continue
            except BridgeAccountGoneError as exc:
                adapter.lose_account(exc.reason)  # type: ignore[attr-defined]
                if self.states[platform] != "degraded":
                    self._set_state(platform, "degraded")
                delay = RECOVERY_FIRST_BACKOFF_SECONDS
                await sleep(SETUP_RECHECK_SECONDS)
                continue
            except Exception as exc:  # noqa: BLE001 — a failed attempt retries
                if self.states[platform] == "not_set_up":
                    adapter.degrade(  # type: ignore[attr-defined]
                        f"{platform} could not resolve its own identity: {type(exc).__name__}")
                    self._set_state(platform, "degraded")
                if _refused(exc):
                    log.error("%s refused Nora's credentials: %s", platform, exc)
                await sleep(delay)
                delay = min(delay * 2, RECOVERY_MAX_BACKOFF_SECONDS)
                continue
            self.promote(platform, identity)

    async def recover_forever(
        self, *, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """One `recover` per platform unresolved at startup, concurrently —
        one platform's backoff never delays another's promotion."""
        unresolved = tuple(p for p, s in self.states.items() if s in _UNRESOLVED)
        if unresolved:
            await asyncio.gather(*(self.recover(p, sleep=sleep) for p in unresolved))

    def _set_state(self, platform: str, state: PlatformState) -> None:
        self.states[platform] = state
        self.publish_states()

    # ---- lookup ------------------------------------------------------------

    def get(self, platform: str) -> PlatformAdapter:
        return self.adapters[platform]

    def identity_for(self, platform: str) -> PlatformIdentity:
        return self.identities[platform]

    def own_ids(self, platform: str) -> frozenset[str]:
        """Every id Nora's own account has on `platform`; empty while it is not known."""
        identity = self.identities.get(platform)
        return identity.aliases if identity is not None else frozenset()

    def _union_aliases(self) -> frozenset[str]:
        if not self.identities:
            return frozenset()
        return frozenset().union(
            *(identity.aliases for identity in self.identities.values()))

    def self_aliases(self) -> LiveSet[str]:
        """Use a live union of immutable aliases for mentions so newly promoted platforms appear
        immediately. Numeric IDs can collide across networks, so self filtering uses only the
        message platform's identity."""
        return self._aliases

    def __contains__(self, platform: str) -> bool:
        return platform in self.adapters

    def __iter__(self):
        return iter(self.adapters.values())

    def __len__(self) -> int:
        return len(self.adapters)


class MediaSourceRegistry:
    """Select media sources by platform because attachment handles belong to their originating
    transport."""

    def __init__(self, sources: Iterable[MediaSource]) -> None:
        self._by_platform: dict[str, MediaSource] = {s.platform: s for s in sources}

    def for_platform(self, platform: str) -> MediaSource | None:
        return self._by_platform.get(platform)
