"""Forward Discord control to the bridge that owns Gateway and music sessions. Return None on stale
snapshots so synchronous readers cannot mistake them for current state. Every transport failure
is None or False, never a fabricated answer."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any
from uuid import uuid4

import aiohttp

from nora.domain.actions import ActionOwner
from nora.domain.identity import PlatformIdentity
from nora.domain.latch import DegradeLatch
from nora.domain.lineage import room_ref
from nora.domain.models import ConversationTarget, NormalizedMessage
from nora.domain.ports import (
    AdapterHealth,
    DiscordPresenceState,
    LinkPreview,
    Mention,
    MusicToolOutcome,
    OutboundAttachment,
    OutboundQuote,
    ReactionResult,
    Roster,
    SendResult,
    Speaker,
    TextStyle,
    VoiceChannelRef,
    speakable,
)
from nora.memory import ActAuthority, EffectRecorder, Outcome
from nora.platform.bridge.client import BridgeAdapter, BridgeEndpoint

log = logging.getLogger("nora.discord.bridge")


class BridgeControlClient:
    """The bridge's `/v1/*` control surface, as the app consumes it."""

    def __init__(self, endpoint: BridgeEndpoint, *,
                 timeout_seconds: float = 30.0, effects: EffectRecorder | None = None) -> None:
        self._endpoint = endpoint
        self._effects = effects
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        self._session: aiohttp.ClientSession | None = None

    def attach_effects(self, effects: EffectRecorder) -> None:
        self._effects = effects

    async def _client(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(headers={
                "Authorization": f"Bearer {self._endpoint.token}"})
        return self._session

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()

    async def music(self, op: str, body: dict[str, Any]) -> dict[str, Any] | None:
        """`POST /v1/music/{op}` → the `outcome` dict, or `None` on any
        transport failure — the `unavailable` half of the read."""
        if self._effects is None or op == "status":
            return await self._music(op, body)
        room = body.get("conversation_id")
        return await self._effects.invoke(
            "bridge.music", f"discord-music:{room}", str(uuid4()),
            ActAuthority(None, room=room_ref("discord", room)), lambda: self._music(op, body),
            judge=lambda result: Outcome(
                "uncertain" if result is None or result.get("status") == "unavailable"
                else "done" if result.get("status") == "ok" else "failed"
            ),
        )

    async def _music(self, op: str, body: dict[str, Any]) -> dict[str, Any] | None:
        try:
            session = await self._client()
            async with session.post(
                    f"{self._endpoint.base_url}/v1/music/{op}", json=body,
                    timeout=self._timeout) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json()
        except (TimeoutError, aiohttp.ClientError, ValueError):
            return None
        return data.get("outcome") if isinstance(data, dict) else None

    async def read(self, op: str, params: dict[str, Any]) -> dict[str, Any] | None:
        """`POST /v1/reads` → `{available, value}` — `available` is the
        bridge's own "the cache could be read" flag; transport failure is
        `None`, which every caller maps to its port's unavailable answer."""
        try:
            session = await self._client()
            async with session.post(
                    f"{self._endpoint.base_url}/v1/reads",
                    json={"op": op, "params": params},
                    timeout=self._timeout) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json()
        except (TimeoutError, aiohttp.ClientError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    async def get(self, path: str) -> dict[str, Any] | None:
        """`GET` on the shared surface — `None` on any non-200/transport
        failure, matching every other method's discipline."""
        try:
            session = await self._client()
            async with session.get(
                    f"{self._endpoint.base_url}{path}",
                    timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json()
        except (TimeoutError, aiohttp.ClientError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    async def voice_state(self, guild_id: str) -> dict[str, Any] | None:
        """`GET /v1/voice/{guild}` → `{session, generation, channel_id}` or
        `None` — the "does a controller session exist" check the send path
        pays for before paying for synthesis."""
        return await self.get(f"/v1/voice/{guild_id}")

    async def speech(self, guild_id: str, audio: bytes,
                     media_type: str) -> bool | None:
        """True confirms streaming, False is a bridge refusal and None leaves transport delivery
        uncertain."""
        if self._effects is None:
            return await self._speech(guild_id, audio, media_type)
        return await self._effects.invoke(
            "bridge.speech", f"discord-voice:{guild_id}", str(uuid4()), ActAuthority(None),
            lambda: self._speech(guild_id, audio, media_type),
            judge=lambda value: Outcome(
                "uncertain" if value is None else "done" if value else "failed"
            ),
        )

    async def _speech(self, guild_id: str, audio: bytes, media_type: str) -> bool | None:
        try:
            session = await self._client()
            async with session.post(
                    f"{self._endpoint.base_url}/v1/voice/{guild_id}/speech",
                    data=audio,
                    headers={"X-Speech-Media-Type": media_type},
                    timeout=self._timeout) as resp:
                if resp.status == 204:
                    return True
                if resp.status in (400, 409, 413, 503):
                    return False
                return None
        except (TimeoutError, aiohttp.ClientError):
            return None


class BridgeMusicTool:
    """Forward music operations to the manager with live voice state. A transport failure or
    wiring gap is unavailable, never a claim about the queue."""

    def __init__(self, *, control: BridgeControlClient) -> None:
        self._control = control

    async def _call(self, op: str, body: dict[str, Any]) -> MusicToolOutcome:
        data = await self._control.music(op, body)
        if data is None:
            return MusicToolOutcome(status="unavailable")
        status = data.get("status")
        if status not in ("ok", "nothing_found", "unavailable"):
            return MusicToolOutcome(status="unavailable")
        return MusicToolOutcome(
            status=status,
            title=data.get("title") if isinstance(data.get("title"), str) else None,
            url=data.get("url") if isinstance(data.get("url"), str) else None,
            queued=bool(data.get("queued")),
            note=str(data.get("note") or ""),
        )

    async def play(
        self, *, conversation_id: str, sender_ids: frozenset[str],
        query_or_url: str,
    ) -> MusicToolOutcome:
        return await self._call("play", {
            "conversation_id": conversation_id,
            "sender_ids": sorted(sender_ids),
            "query_or_url": query_or_url,
        })

    async def skip(self, *, conversation_id: str) -> MusicToolOutcome:
        return await self._call("skip", {"conversation_id": conversation_id})

    async def top(self, *, conversation_id: str, position: int) -> MusicToolOutcome:
        return await self._call("top", {
            "conversation_id": conversation_id, "position": position})

    async def stop(self, *, conversation_id: str) -> MusicToolOutcome:
        return await self._call("stop", {"conversation_id": conversation_id})

    async def status(self, *, conversation_id: str) -> MusicToolOutcome:
        return await self._call("status", {"conversation_id": conversation_id})

    async def set_volume(self, *, conversation_id: str, percent: int) -> MusicToolOutcome:
        return await self._call("set_volume", {
            "conversation_id": conversation_id, "percent": percent})


class BridgeVoicePresence:
    """`VoicePresenceSource` over `/v1/reads` op `voice_presence`. NEVER
    raises; `None` is "the bridge could not read the cache", an absent key
    is that member's real "not in voice"."""

    def __init__(self, *, control: BridgeControlClient) -> None:
        self._control = control

    async def in_voice(
        self, *, member_ids: frozenset[str],
    ) -> dict[str, VoiceChannelRef] | None:
        if not member_ids:
            return {}
        data = await self._control.read(
            "voice_presence", {"member_ids": sorted(member_ids)})
        if data is None or not data.get("available"):
            return None
        members = data.get("value") or {}
        return {
            mid: VoiceChannelRef(
                channel_id=str(ref.get("channel_id") or ""),
                channel_name=ref.get("channel_name"),
            )
            for mid, ref in members.items()
            if isinstance(ref, dict) and ref.get("channel_id")
        }


class BridgeDiscordPresence:
    """`DiscordPresenceSource` over `/v1/reads` op `member_presence`.
    NEVER raises; `None` is "the bridge could not read the cache"."""

    def __init__(self, *, control: BridgeControlClient) -> None:
        self._control = control

    async def presence(
        self, *, member_ids: frozenset[str],
    ) -> dict[str, DiscordPresenceState] | None:
        if not member_ids:
            return {}
        data = await self._control.read(
            "member_presence", {"member_ids": sorted(member_ids)})
        if data is None or not data.get("available"):
            return None
        states = data.get("value") or {}
        return {
            mid: DiscordPresenceState(
                status=str(s.get("status") or "offline"),
                game=s.get("game"), listening=s.get("listening"),
                custom_status=s.get("custom_status"),
            )
            for mid, s in states.items() if isinstance(s, dict)
        }


class BridgeDiscordRoster:
    """`RosterSource` over `/v1/reads` op `roster`, the bridge's `held_roster`:
    `available=False` on any read failure, never an empty room."""

    platform = "discord"

    def __init__(self, *, control: BridgeControlClient) -> None:
        self._control = control

    async def roster(self, *, conversation_id: str) -> Roster:
        data = await self._control.read(
            "roster", {"conversation_id": conversation_id})
        if data is None or not data.get("available"):
            return Roster(available=False)
        value = data.get("value") or {}
        return Roster(
            available=True,
            members=tuple(frozenset(str(i) for i in ids) for ids in value.get("members") or ()),
            member_names={
                key: tuple(names) for key, names in (value.get("member_names") or {}).items()
            },
            room_name=str(value.get("room_name") or ""),
            server_name=str(value.get("server_name") or ""),
        )


class BridgeChannelDirectory:
    """Cache each server's listing because synchronous policy checks cannot await bridge reads. Once
    stale, return None. A callable `guild_ids` is re-read each refresh, so a policy reload's new
    guild is enumerated without a restart."""

    def __init__(
        self, *, control: BridgeControlClient,
        guild_ids: Iterable[str] | Callable[[], Iterable[str]] = (),
        ttl_seconds: float = 30.0, read_seconds: float = 10.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._control, self._read_seconds = control, read_seconds
        self._guild_ids = guild_ids
        self._ttl = ttl_seconds
        self._clock = clock
        #: Each server's read time, taken before the read, with its channels, threads and the
        #: channels' categories, None from a bridge that does not tell them.
        self._held: dict[
            str, tuple[float, dict[str, str], dict[str, str], dict[str, str] | None]] = {}

    async def refresh(self) -> None:
        """Read every server at once, each on its own, so one that hangs holds up no other. A
        server the bridge cannot list is forgotten (unavailable), never synthesized as empty."""
        guild_ids = set(self._guild_ids() if callable(self._guild_ids) else self._guild_ids)
        for gone in self._held.keys() - guild_ids:
            del self._held[gone]
        await asyncio.gather(*(self._refresh_one(guild_id) for guild_id in guild_ids))

    async def _refresh_one(self, guild_id: str) -> None:
        asked = self._clock()
        try:
            async with asyncio.timeout(self._read_seconds):
                data = await self._control.read("channels", {"guild_id": guild_id})
        except TimeoutError:
            data = None
        value = data.get("value") if data and data.get("available") else None
        channels, threads, categories = (
            (value.get(key) for key in ("channels", "threads", "categories"))
            if isinstance(value, dict) else (None, None, None))
        if not isinstance(channels, dict):
            self._held.pop(guild_id, None)
            return
        self._held[guild_id] = (
            asked, {str(k): str(v) for k, v in channels.items()},
            {str(k): str(v) for k, v in threads.items()} if isinstance(threads, dict) else {},
            {str(k): str(v) for k, v in categories.items()}
            if isinstance(categories, dict) else None)

    async def run(self, *, interval_seconds: float = 5.0) -> None:
        """The refresh loop the composition spawns as a background task —
        keeps the snapshot younger than `ttl_seconds` so policy reads stay
        live while the bridge is up."""
        while True:
            try:
                await self.refresh()
            except Exception:  # the loop outlives one failed round
                log.exception("bridge channel directory refresh failed")
            await asyncio.sleep(interval_seconds)

    def _fresh(self, guild_id: str) -> bool:
        return guild_id in self._held and self.listing_age(guild_id=guild_id) <= self._ttl

    def guild_channels(self, *, guild_id: str) -> Mapping[str, str] | None:
        return self._held[guild_id][1] if self._fresh(guild_id) else None

    def guild_categories(self, *, guild_id: str) -> Mapping[str, str] | None:
        return self._held[guild_id][3] if self._fresh(guild_id) else None

    def listing_age(self, *, guild_id: str) -> float:
        return self._clock() - self._held[guild_id][0]

    def parent_channel(self, *, channel_id: str) -> str | None:
        return next((threads[channel_id] for guild_id, (_, _, threads, _) in self._held.items()
                     if channel_id in threads and self._fresh(guild_id)), None)


class BridgeDiscordAdapter(DegradeLatch):
    """Use shared bridge transport for text and add Discord-specific voice forwarding. Voice keeps
    the direct path's order: refuse before paying, forward bounded bytes, fall back to text."""

    def __init__(
        self, *,
        delegate: BridgeAdapter,
        control: BridgeControlClient,
        speaker: Speaker | None = None,
    ) -> None:
        self.platform = delegate.platform
        self._delegate = delegate
        self._control = control
        self._speaker = speaker
        self._owns_control = True
        self._own_handle: str | None = None
        self._handle_fetched = False
        # ONE latch with the text delegate: the voice branch below is gated
        # by the same state the delegate's sends are.
        self.share_latch(delegate)

    def bind_owner(self, owner: ActionOwner | None) -> BridgeDiscordAdapter:
        bound = BridgeDiscordAdapter(
            delegate=self._delegate.bind_owner(owner),
            control=self._control, speaker=self._speaker)
        bound._owns_control = False
        return bound

    @property
    def action_owner(self) -> ActionOwner | None:
        """The delegate's bound owner, surfaced so `Deliverer`'s record-first
        `live_invocation` binding never rebinds over a real work owner."""
        return self._delegate.action_owner

    async def close(self) -> None:
        await self._delegate.close()
        if self._owns_control:
            await self._control.close()

    async def resolve_identity(self) -> PlatformIdentity:
        return await self._delegate.resolve_identity()

    async def own_handle(self) -> str | None:
        """Memoize the bridge's self handle for display. None affects presentation only."""
        if not self._handle_fetched:
            self._handle_fetched = True
            data = await self._control.get("/v1/self")
            handle = (data or {}).get("handle")
            self._own_handle = handle if isinstance(handle, str) else None
        return self._own_handle

    async def listen(
        self, *, on_message: Callable[[NormalizedMessage], Awaitable[None]],
    ) -> None:
        # Inbound is owned by the stream reader in bridge mode; the adapter's
        # listen idles exactly as `BridgeAdapter.listen` does.
        await self._delegate.listen(on_message=on_message)

    async def send(
        self,
        *,
        target: ConversationTarget,
        text: str,
        mentions: tuple[Mention, ...] = (),
        styles: tuple[TextStyle, ...] = (),
        preview: LinkPreview | None = None,
        attachments: tuple[OutboundAttachment, ...] = (),
        quote: OutboundQuote | None = None,
    ) -> SendResult:
        if target.voice:
            spoken = await self._send_voice(target=target, text=text)
            if spoken.ok or spoken.uncertain:
                # An UNCERTAIN voice send may already have played — falling
                # back to text would be a second effect, never allowed.
                return spoken
            # The same fallback the direct adapter made: speech is a surface
            # of an ordinary room — an answer the room can read beats an
            # answer nobody gets.
            log.info(
                "voice reply for %s could not be spoken — sending it as text",
                target.conversation_id,
            )
        return await self._delegate.send_via_bridge(
            target, text, mentions=mentions, styles=styles,
            preview=preview, attachments=attachments, quote=quote)

    async def _send_voice(
        self, *, target: ConversationTarget, text: str,
    ) -> SendResult:
        if self._speaker is None:
            log.warning(
                "voice-channel send to %s but no speaker wired — voice "
                "replies stay silent (config [speech.tts])",
                target.conversation_id,
            )
            return SendResult(ok=False)
        if not speakable(text):
            log.info(
                "voice-channel send refused: not speakable (target=%s)",
                target.conversation_id,
            )
            return SendResult(ok=False)
        # Verify this guild has a live controller before paying for synthesis.
        guild_id, _, _ = target.conversation_id.partition("/")
        state = await self._control.voice_state(guild_id)
        if state is None or not state.get("session"):
            log.info(
                "voice reply for %s not synthesized: no live voice session "
                "for guild %s (bridge %s)",
                target.conversation_id, guild_id,
                "unreachable" if state is None else "has none",
            )
            return SendResult(ok=False)
        result = await self._speaker.speak(text=text)
        if not result.available or not result.audio:
            log.warning(
                "voice-channel send failed: tts unavailable (reason=%s)",
                result.reason,
            )
            return SendResult(ok=False)
        # Keep the same generation. None means playback may have happened and cannot be retried.
        # Only a definite refusal permits ordinary fallback.
        ok = await self._control.speech(guild_id, result.audio, result.media_type)
        return SendResult(ok=bool(ok), uncertain=ok is None)

    async def react(
        self,
        *,
        target: ConversationTarget,
        emoji: str,
        to_author: str,
        to_timestamp: int,
        to_message_id: str = "",
        remove: bool = False,
    ) -> ReactionResult:
        return await self._delegate.react(
            target=target, emoji=emoji, to_author=to_author,
            to_timestamp=to_timestamp, to_message_id=to_message_id,
            remove=remove)

    async def poll(self, *, target: ConversationTarget, question: str,
                   options: tuple[str, ...], multiple: bool) -> SendResult:
        return await self._delegate.poll(
            target=target, question=question, options=options, multiple=multiple)

    async def vote(self, *, target: ConversationTarget, poll: str,
                   options: tuple[str, ...]) -> SendResult:
        return await self._delegate.vote(target=target, poll=poll, options=options)

    async def health(self) -> AdapterHealth:
        return await self._delegate.health()


__all__ = [
    "BridgeChannelDirectory",
    "BridgeControlClient",
    "BridgeDiscordAdapter",
    "BridgeDiscordPresence",
    "BridgeDiscordRoster",
    "BridgeMusicTool",
    "BridgeVoicePresence",
]
