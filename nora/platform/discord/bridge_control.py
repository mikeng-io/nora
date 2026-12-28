"""Ask the bridge that owns the Gateway and the music sessions: its reads through the `platform`
contract, its player and speech through `voice`. Return None on stale snapshots so
synchronous readers cannot mistake them for current state. Every transport failure is None or
False, never a fabricated answer."""

from __future__ import annotations

import asyncio
import base64
import logging
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any
from uuid import uuid4

from nora.domain.actions import ActionOwner, NeverSentError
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
    SendResult,
    Speaker,
    TextStyle,
    VoiceChannelRef,
    speakable,
)
from nora.infra.voice.http_controller import EARLIER_RUN
from nora.memory import ActAuthority, EffectRecorder, Outcome
from nora.platform.bridge.calls import (
    BridgeCalls,
    BridgeEndpoint,
    BridgeUnavailableError,
    server_listing,
)
from nora.platform.bridge.client import BridgeAdapter
from nora.platform.bridge.contract import MAX_ASKED_ACCOUNTS
from nora.platform.discord import music_messages as m

log = logging.getLogger("nora.discord.bridge")


class Voiced(StrEnum):
    """What became of a request to the player or to speech."""

    DONE = "done"
    REFUSED = "refused"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class VoiceAnswer:
    """How a request ended, the bridge's word for why it was refused, and what its result says."""

    ended: Voiced
    reason: str | None = None
    said: Mapping[str, Any] = field(default_factory=dict)


_VOICE_SECONDS, _FIRST_PAUSE_SECONDS, _LONGEST_PAUSE_SECONDS = 60.0, 0.2, 2.0


_JUDGED = {Voiced.DONE: Outcome("done"), Voiced.REFUSED: Outcome("failed"),
           Voiced.UNKNOWN: Outcome("uncertain")}


def _judged(answer: VoiceAnswer) -> Outcome:
    return _JUDGED[answer.ended]


class BridgeControlClient:
    """The Discord bridge beside what Nora sends: `calls` for its reads, and here its player and
    voice. A request keeps one identity through all its attempts, so asking again after a lost
    answer neither plays nor says it twice."""

    def __init__(self, endpoint: BridgeEndpoint, *, voice_seconds: float = _VOICE_SECONDS,
                 effects: EffectRecorder | None = None) -> None:
        self.calls = BridgeCalls(endpoint)
        self._voice_seconds = voice_seconds
        self._effects = effects

    def attach_effects(self, effects: EffectRecorder) -> None:
        self._effects = effects

    async def close(self) -> None:
        await self.calls.close()

    async def player(self, guild_id: str) -> dict[str, Any] | None:
        """What a server's player says of itself: its connection's run, what plays and what comes
        next. None when the bridge cannot be asked or has no such server."""
        try:
            return (await self.calls.players()).get(guild_id)
        except BridgeUnavailableError:
            return None

    async def music(self, kind: str, asked_in: str, **said: Any) -> VoiceAnswer:
        """Ask the player of the server of the room `asked_in` for one thing."""
        operation = {"id": str(uuid4()), "kind": kind, "subject": asked_in.partition("/")[0],
                     **said}
        if self._effects is None:
            return await self._until_answered(operation)
        return await self._effects.invoke(
            "bridge.music", f"discord-music:{asked_in}", operation["id"],
            ActAuthority(None, room=room_ref("discord", asked_in)),
            lambda: self._until_answered(operation), judge=_judged)

    async def speech(self, guild_id: str, run: str, audio: bytes, media_type: str) -> VoiceAnswer:
        """Have a reply said on this run of the server's connection."""
        operation = {"id": str(uuid4()), "kind": "say", "subject": guild_id, "run": run,
                     "media_type": media_type, "audio": base64.b64encode(audio).decode("ascii")}
        if self._effects is None:
            return await self._until_answered(operation)
        return await self._effects.invoke(
            "bridge.speech", f"discord-voice:{guild_id}", operation["id"], ActAuthority(None),
            lambda: self._until_answered(operation), judge=_judged)

    async def _until_answered(self, operation: Mapping[str, Any]) -> VoiceAnswer:
        clock = asyncio.get_running_loop().time
        until, pause, reached = clock() + self._voice_seconds, _FIRST_PAUSE_SECONDS, False
        while True:
            try:
                outcome, result = await self.calls.submit(operation, contract="voice")
            except BridgeUnavailableError as exc:
                if exc.status is not None and exc.status < 500:
                    return VoiceAnswer(
                        Voiced.UNKNOWN if reached else Voiced.REFUSED, "not_served")
                if not reached and isinstance(exc, NeverSentError):
                    return VoiceAnswer(Voiced.REFUSED, "nobody_answers")
                outcome, result, reached = "", {}, True
            if outcome == "complete":
                return VoiceAnswer(Voiced.DONE, said=result)
            if outcome in ("rejected", "denied", "unsupported"):
                return VoiceAnswer(Voiced.REFUSED, result.get("reason") or outcome)
            if outcome == "uncertain":
                return await self._why_uncertain(str(operation["id"]))
            reached = reached or outcome == "pending"
            if clock() + pause >= until:
                return VoiceAnswer(Voiced.UNKNOWN if reached else Voiced.REFUSED, "no_answer")
            await asyncio.sleep(pause)
            pause = min(2 * pause, _LONGEST_PAUSE_SECONDS)

    async def _why_uncertain(self, operation_id: str) -> VoiceAnswer:
        """Refused only when the bridge's record says that it came too late to be begun."""
        try:
            record = await self.calls.operation(operation_id, contract="voice") or {}
        except BridgeUnavailableError:
            record = {}
        reason = record.get("reason")
        return VoiceAnswer(
            Voiced.REFUSED if reason == EARLIER_RUN else Voiced.UNKNOWN,
            reason if isinstance(reason, str) else None)

    async def activity(self, kind: str, people: Iterable[str]) -> list[dict[str, Any]] | None:
        """What `people` are doing as `kind` asks, None unless all of them could be asked."""
        told: list[dict[str, Any]] = []
        asked = sorted(people)
        for at in range(0, len(asked), MAX_ASKED_ACCOUNTS):
            some = await self.calls.all_of(
                "activity", kind=kind, people=asked[at:at + MAX_ASKED_ACCOUNTS])
            if some is None or not some.found:
                return None
            told.extend(some.items)
        return told


class BridgeMusicTool:
    """The player's tools over the bridge. A transport failure or wiring gap is unavailable, never
    a claim about the queue."""

    def __init__(self, *, control: BridgeControlClient) -> None:
        self._control = control

    @staticmethod
    def _told(answer: VoiceAnswer) -> MusicToolOutcome:
        if answer.ended is Voiced.UNKNOWN:
            return MusicToolOutcome(status="unavailable", uncertain=True)
        if answer.ended is not Voiced.DONE:
            reason = answer.reason or ""
            return MusicToolOutcome(
                status="nothing_found" if reason in m.NOTHING_REASONS else "unavailable",
                note=m.MUSIC_REASONS.get(reason, ""))
        song = answer.said.get("song")
        song = song if isinstance(song, Mapping) else {}
        return MusicToolOutcome(status="ok", title=song.get("title"), url=song.get("address"),
                                queued=answer.said.get("waits") is True)

    async def _ask(self, kind: str, room: str, **said: Any) -> MusicToolOutcome:
        return self._told(await self._control.music(kind, room, room=room, **said))

    async def play(
        self, *, conversation_id: str, sender_ids: frozenset[str],
        query_or_url: str,
    ) -> MusicToolOutcome:
        return await self._ask(
            "add", conversation_id, accounts=sorted(sender_ids), wanted=query_or_url)

    async def skip(self, *, conversation_id: str) -> MusicToolOutcome:
        return await self._ask("go_past", conversation_id)

    async def top(self, *, conversation_id: str, position: int) -> MusicToolOutcome:
        if position < 1:
            return self._told(VoiceAnswer(Voiced.REFUSED, "nothing_there"))
        return await self._ask("put_next", conversation_id, position=position)

    async def stop(self, *, conversation_id: str) -> MusicToolOutcome:
        return await self._ask("clear", conversation_id)

    async def status(self, *, conversation_id: str) -> MusicToolOutcome:
        told = await self._control.player(conversation_id.partition("/")[0])
        if told is None:
            return MusicToolOutcome(status="unavailable")
        now = told.get("now")
        if not isinstance(now, dict):
            return self._told(VoiceAnswer(Voiced.REFUSED, "nothing_playing"))
        return MusicToolOutcome(status="ok", title=now.get("title"), url=now.get("address"))

    async def set_volume(self, *, conversation_id: str, percent: int) -> MusicToolOutcome:
        if not 0 <= percent <= 200:
            return self._told(VoiceAnswer(Voiced.REFUSED, "out_of_range"))
        told = await self._control.player(conversation_id.partition("/")[0])
        if told is None:
            return MusicToolOutcome(status="unavailable")
        if not isinstance(run := told.get("run"), str):
            return self._told(VoiceAnswer(Voiced.REFUSED, "nothing_playing"))
        answer = await self._control.music(
            "set_volume", conversation_id, run=run, percent=percent)
        if answer.ended is Voiced.DONE:
            return MusicToolOutcome(status="ok", note=m.volume_line(percent))
        return self._told(answer)


class BridgeVoicePresence:
    """`VoicePresenceSource` over the bridge's activity. NEVER raises; `None` is "the bridge could
    not read the cache", an absent key is that member's real "not in voice"."""

    def __init__(self, *, control: BridgeControlClient) -> None:
        self._control = control

    async def in_voice(
        self, *, member_ids: frozenset[str],
    ) -> dict[str, VoiceChannelRef] | None:
        told = await self._control.activity("in_voice", member_ids)
        if told is None:
            return None
        return {
            str(item["id"]): VoiceChannelRef(
                channel_id=str(item["room"]["id"]).rpartition("/")[2],
                channel_name=item["room"].get("name"))
            for item in told if isinstance(item.get("room"), dict)}


class BridgeDiscordPresence:
    """`DiscordPresenceSource` over the bridge's activity.
    NEVER raises; `None` is "the bridge could not read the cache"."""

    def __init__(self, *, control: BridgeControlClient) -> None:
        self._control = control

    async def presence(
        self, *, member_ids: frozenset[str],
    ) -> dict[str, DiscordPresenceState] | None:
        told = await self._control.activity("online", member_ids)
        if told is None:
            return None
        return {
            str(item["id"]): DiscordPresenceState(
                status=str(item.get("state") or "offline"), game=item.get("game"),
                listening=item.get("listening"), custom_status=item.get("custom_status"))
            for item in told}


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
        #: channels' categories.
        self._held: dict[
            str, tuple[float, dict[str, str], dict[str, str], dict[str, str]]] = {}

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
                told = await self._control.calls.all_of("rooms", within=guild_id)
        except TimeoutError:
            told = None
        if told is None or not told.found:
            self._held.pop(guild_id, None)
            return
        listing = server_listing(told.items)
        self._held[guild_id] = (asked, listing.channels, listing.threads, listing.categories)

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

    def bind_owner(self, owner: ActionOwner | None, *, after: int = 0) -> BridgeDiscordAdapter:
        bound = BridgeDiscordAdapter(
            delegate=self._delegate.bind_owner(owner, after=after),
            control=self._control, speaker=self._speaker)
        bound._owns_control = False
        return bound

    def answering(self, conversation_id: str) -> BridgeDiscordAdapter:
        """As the delegate's: a facade that may write to the one private chat it answers."""
        bound = self.bind_owner(self.action_owner)
        bound._delegate = bound._delegate.answering(conversation_id)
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

    async def own_address(self) -> str | None:
        return await self._delegate.own_address()

    async def own_handle(self) -> str | None:
        """Memoize the bridge's self handle for display. None affects presentation only."""
        if not self._handle_fetched:
            self._handle_fetched = True
            self._own_handle = await self._delegate.own_name()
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
        player = await self._control.player(guild_id)
        player = player or {}
        run = player.get("run")
        if not isinstance(run, str):
            log.info(
                "voice reply for %s not synthesized: no live voice session "
                "for guild %s (bridge %s)",
                target.conversation_id, guild_id,
                "has none" if player else "unreachable",
            )
            return SendResult(ok=False)
        # Said in the room it answers, and nowhere else: she may have been moved meanwhile.
        if not target.voice_room or (player.get("room") or {}).get("id") != target.voice_room:
            log.info("voice reply for %s not said: she is not in the voice room it was heard in",
                     target.conversation_id)
            return SendResult(ok=False)
        result = await self._speaker.speak(text=text)
        if not result.available or not result.audio:
            log.warning(
                "voice-channel send failed: tts unavailable (reason=%s)",
                result.reason,
            )
            return SendResult(ok=False)
        # Said on the connection seen above or not at all. One that may have been said is never
        # written as well: only a definite refusal permits the ordinary fallback.
        answer = await self._control.speech(guild_id, run, result.audio, result.media_type)
        return SendResult(ok=answer.ended is Voiced.DONE,
                          uncertain=answer.ended is Voiced.UNKNOWN)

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
    "BridgeMusicTool",
    "BridgeVoicePresence",
    "VoiceAnswer",
    "Voiced",
]
