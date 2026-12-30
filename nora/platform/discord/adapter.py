"""DiscordAdapter — a `PlatformAdapter` implementation.

Mirrors `nora.platform.signal.adapter.SignalAdapter`'s composition: a thin
class wiring together a listener/parser/sender, adapted to Discord's
transport — a Gateway WebSocket (`discord.py`) instead of an SSE stream, and
REST calls instead of signal-cli's JSON-RPC.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

import discord

from ...domain.latch import DegradeLatch
from ...domain.models import ConversationTarget, NormalizedMessage
from ...domain.observations import Observation
from ...domain.ports import (
    AdapterHealth,
    LinkPreview,
    Mention,
    OutboundAttachment,
    OutboundQuote,
    PlatformIdentity,
    ReactionResult,
    SendResult,
    TextStyle,
    speakable,
)
from ...infra.voice.hub import Spoken, VoiceControllerHub
from .channels import ClientChannelDirectory
from .command_acts import DiscordCommandActs
from .listener import DiscordListener
from .music_commands import people_in_voice, ready_step
from .music_commands import register as register_music_commands
from .music_commands import resume_persisted_sessions as resume_persisted_music_sessions
from .music_manager import MusicPlayerManager
from .music_notify import ResolveMusicChannel, no_music_channel
from .observation_parser import (
    parse_discord_member_add,
    parse_discord_member_remove,
    parse_discord_member_update,
)
from .parser import (
    parse_discord_delete,
    parse_discord_edit,
    parse_discord_message,
    parse_discord_reaction,
)
from .react import DiscordReactor
from .roster import live_client, reader_rows
from .self_id import derive_identity
from .send import DEFAULT_API_BASE, DiscordSender

log = logging.getLogger("nora.platform.discord")


class DiscordAdapter(DegradeLatch):
    platform = "discord"

    def __init__(
        self,
        token: str,
        *,
        base_url: str = DEFAULT_API_BASE,
        music_manager: MusicPlayerManager | None = None,
        speaker: Any = None,
        voice_hub: VoiceControllerHub | None = None,
        voice_guild_ids: frozenset[str] = frozenset(),
        resolve_music_channel: ResolveMusicChannel = no_music_channel,
        command_acts: DiscordCommandActs | None = None,
    ) -> None:
        self._token = token
        self._command_acts = command_acts
        self._base_url = base_url
        # Mentions resolve against the member list this adapter's own live
        # gateway connection holds — never a REST read per send.
        self._sender = DiscordSender(
            token, base_url=base_url,
            reader_rows=lambda room: reader_rows(
                self.current_client(), self._listener, room))
        self._reactor = DiscordReactor(token, base_url=base_url)
        self._identity: PlatformIdentity | None = None
        self._own_id = ""
        # Reuse the identity response to avoid a second lookup. None until resolution or when
        # Discord supplies no username.
        self._own_handle: str | None = None
        # The music control surface — `None` when `[music] enabled = false`
        # (nora/app/composition.py), which keeps this adapter unchanged for
        # every deployment that hasn't turned the feature on.
        self._music_manager = music_manager
        # Inject routing so the adapter need not load policy. None uses the channel where the
        # session started.
        self._resolve_music_channel = resolve_music_channel
        # Unwired deployments omit both speaker and controller hub. `voice_guild_ids` is only the
        # join allow-list, not part of how a reply is routed.
        self._speaker = speaker
        self._voice_hub = voice_hub
        self._voice_guild_ids = set(voice_guild_ids)
        # Build per listen attempt because a closed Discord client cannot be reused: its start()
        # returns at once, and a listen that returns would make the supervisor hot-loop.
        self._listener: DiscordListener | None = None
        # Share the gateway channel cache with server policy expansion.
        self._channels = ClientChannelDirectory(self.current_client)
        # Voice membership requires a live client because turn context lacks current channel state.
        self._current_client: discord.Client | None = None

    async def resolve_identity(self) -> PlatformIdentity:
        """Memoize the first identity result so health polling can reuse it."""
        if self._identity is None:
            primary, identifiers, handle = await derive_identity(
                self._token, base_url=self._base_url,
            )
            self._own_id = primary
            self._own_handle = handle
            self._identity = PlatformIdentity(
                platform=self.platform, primary=primary, identifiers=identifiers,
            )
        return self._identity

    async def own_handle(self) -> str | None:
        """Reuse the identity response for display and omit the discriminator for unique usernames.
        Never treat a mutable handle as an identity."""
        if self._identity is None:
            await self.resolve_identity()
        return self._own_handle

    async def listen(
        self, *, on_message: Callable[[NormalizedMessage], Awaitable[None]],
        on_observation: Callable[[Observation], Awaitable[None]] | None = None,
        on_resumed: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        """Parse messages internally before dispatching them to the normalized listener."""
        if self._identity is None:
            await self.resolve_identity()

        # One client, one listener, PER ATTEMPT — see `__init__`.
        intents = discord.Intents.default()
        intents.message_content = True  # privileged
        intents.guilds = True
        intents.members = True          # privileged; the roster read needs it
        intents.presences = True        # privileged; presence intent
        intents.guild_scheduled_events = True  # scheduled-event observations
        client = discord.Client(intents=intents)
        self._current_client = client

        async def _register_music_commands() -> None:
            # The command tree shares the gateway client's lifecycle.
            if self._music_manager is not None:
                with ready_step("commands"):
                    await register_music_commands(
                        client, self._music_manager,
                        hub=self._voice_hub,
                        voice_guild_ids=frozenset(self._voice_guild_ids),
                        resolve_music_channel=self._resolve_music_channel,
                        client_getter=self.current_client,
                        admission=self._outside_private_threads,
                        command_acts=self._command_acts,
                    )
                # Safe to run on every on_ready, not just a genuine boot
                # (resume_persisted_sessions's own guard against clobbering
                # an already-live player).
                with ready_step("saved music"):
                    await resume_persisted_music_sessions(
                        client, self._music_manager, hub=self._voice_hub,
                        resolve_music_channel=self._resolve_music_channel,
                        client_getter=self.current_client,
                        command_acts=self._command_acts,
                    )
                # Check audio progress on every ready event because a wedged controller may never
                # report a stop.
                self._music_manager.start_liveness_watch(
                    people_in_voice(self.current_client))
            # Adopt boot sessions even without persisted music because wake-only speech still needs
            # the controller connection.
            if self._voice_hub is not None:
                await self._voice_hub.adopt_boot_voice_sessions(self._voice_guild_ids)

        self._listener = DiscordListener(
            client, self._token, on_ready_extra=_register_music_commands,
            on_resumed_extra=on_resumed)

        # Serialize per channel because discord.py schedules messages and edits independently and
        # the edit can overtake its original.
        channel_locks: dict[str, asyncio.Lock] = {}

        def _lock_for(raw_message: Any) -> asyncio.Lock:
            key = str(getattr(getattr(raw_message, "channel", None), "id", ""))
            return channel_locks.setdefault(key, asyncio.Lock())

        async def _on_discord_message(raw_message: Any) -> None:
            if (await self._channels.place_message(raw_message)).refused is not None:
                return
            message = parse_discord_message(raw_message, own_id=self._own_id)
            if message is not None:
                async with _lock_for(raw_message):
                    await on_message(message)

        # An edit reaches the SAME `on_message` as a new message: it is a
        # `NormalizedMessage` with `edit_of` set, and ingest routes it
        # as it does for every other network.
        async def _on_discord_edit(raw_message: Any) -> None:
            if (await self._channels.place_message(raw_message)).refused is not None:
                return
            message = parse_discord_edit(raw_message, own_id=self._own_id)
            if message is not None:
                async with _lock_for(raw_message):
                    await on_message(message)

        # A reaction or a delete reaches the SAME `on_message` too, as a
        # `NormalizedMessage` with `touch` set,
        # under the channel's lock so it cannot race the message it touches.
        async def _on_discord_touch(kind: str, payload: Any) -> None:
            # Raw events name only their own channel, so a thread is placed through the cache or
            # Discord itself; a private thread, or one that cannot be read, is dropped here.
            place = await self._channels.place(channel_id=str(getattr(payload, "channel_id", "")))
            if place.refused is not None:
                return
            parent = place.parent
            message = (parse_discord_delete(payload, room_channel_id=parent)
                       if kind == "delete"
                       else parse_discord_reaction(
                           payload, own_id=self._own_id, room_channel_id=parent,
                           removed=kind == "reaction_remove"))
            if message is not None:
                key = str(getattr(payload, "channel_id", ""))
                async with channel_locks.setdefault(key, asyncio.Lock()):
                    await on_message(message)

        try:
            await self._listener.listen(
                _on_discord_message, _on_discord_edit, _on_discord_touch,
                self._observation_dispatcher(on_observation))
        finally:
            # Close after failed login too because discord.py closes connection failures but
            # otherwise leaks one HTTP session per retry.
            with contextlib.suppress(Exception):
                await client.close()
            self._current_client = None

    def _observation_dispatcher(
        self, on_observation: Callable[[Observation], Awaitable[None]] | None,
    ) -> Callable[[str, Any], Awaitable[None]]:
        # Membership deltas — the same (kind, payload) dispatch the bridge's
        # `_observations` runs (`bridge_app.py`), parsed to `Observation`s the
        # onboarding reconciler marks its collection dirty on.
        async def dispatch(kind: str, payload: Any) -> None:
            if on_observation is None:
                return
            account_key = str(self._own_id or "")
            observation = (
                parse_discord_member_add(payload, account_key=account_key)
                if kind == "member_join"
                else parse_discord_member_remove(payload, account_key=account_key)
                if kind == "member_remove"
                else parse_discord_member_update(payload[1], account_key=account_key)
                if kind == "member_update" and isinstance(payload, tuple)
                else None)
            if observation is not None:
                await on_observation(observation)

        return dispatch

    async def _outside_private_threads(self, interaction: Any) -> bool:
        """Refuse a command from a private thread without an answer; others run as before."""
        channel_id = str(getattr(interaction, "channel_id", "") or "")
        place = await self._channels.place(
            channel_id=channel_id, channel=getattr(interaction, "channel", None))
        return place.refused is None

    async def _thread_refused(self, target: ConversationTarget) -> bool:
        """An effect aimed at a private thread, or one that cannot be read, is refused first."""
        return bool(target.thread) and (
            await self._channels.place(channel_id=target.thread)).refused is not None

    def current_client(self) -> discord.Client | None:
        """Return None with no live connection attempt; a tool must read that as unavailable."""
        return self._current_client

    def current_listener(self) -> DiscordListener | None:
        return self._listener

    def live_client(self) -> discord.Client | None:
        """The client only while its gateway answers, for a read of what is so now."""
        client: discord.Client | None = live_client(self._current_client, self._listener)
        return client

    @property
    def command_acts(self) -> DiscordCommandActs | None:
        return self._command_acts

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
        if await self._thread_refused(target):
            return SendResult(ok=False)
        # Require both synthesis and controller playback for spoken replies. Route on the turn, not
        # the room: a typed question in a voice room still gets text.
        if target.voice:
            spoken = await self._send_voice(target=target, text=text)
            if spoken.ok or spoken.uncertain:
                # One that may have been said is never written as well.
                return spoken
            # Fall back to the room's text channel when speech cannot be delivered.
            log.info(
                "voice reply for %s could not be spoken — sending it as text",
                target.conversation_id,
            )
        return await self._sender.send(
            target, text, mentions=mentions, styles=styles, preview=preview,
            attachments=attachments, quote=quote,
        )

    async def _send_voice(self, *, target: ConversationTarget, text: str) -> SendResult:
        if self._speaker is None or self._voice_hub is None:
            log.warning(
                "voice-channel send to %s but speaker/voice hub unset — "
                "voice replies stay silent (config [speech.tts])",
                target.conversation_id,
            )
            return SendResult(ok=False)
        if not speakable(text):
            # A long opaque string must not be read aloud: the caller either
            # rewords the reply or sends it text-only (`speakable`), and
            # `send` above posts it as text.
            log.info(
                "voice-channel send refused: not speakable (target=%s)",
                target.conversation_id,
            )
            return SendResult(ok=False)
        # Check this guild's controller before paid synthesis because recording permission does not
        # guarantee playback wiring.
        guild_id, _, _ = target.conversation_id.partition("/")
        session = await self._voice_hub.found(guild_id)
        if session is None:
            log.info(
                "voice reply for %s not synthesized: no live voice session for "
                "guild %s", target.conversation_id, guild_id,
            )
            return SendResult(ok=False)
        run = session.run
        if not target.voice_room or session.room != target.voice_room:
            log.info("voice reply for %s not said: she is not in the voice room it was heard in",
                     target.conversation_id)
            return SendResult(ok=False)
        result = await self._speaker.speak(text=text)
        if not result.available or not result.audio:
            log.warning("voice-channel send failed: tts unavailable (reason=%s)", result.reason)
            return SendResult(ok=False)
        if self._voice_hub.generation_for(guild_id) != run:
            # Another run by now, perhaps in another room: it is written instead.
            return SendResult(ok=False)
        spoken = await self._voice_hub.stream_speech(guild_id, result.audio, result.media_type)
        return SendResult(ok=spoken is Spoken.SAID, uncertain=spoken is Spoken.UNKNOWN)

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
        """Require the original snowflake because author and timestamp cannot reconstruct a Discord
        message ID."""
        if await self._thread_refused(target):
            return ReactionResult(ok=False)
        return await self._reactor.react(
            target=target, emoji=emoji, to_message_id=to_message_id, remove=remove,
        )

    async def health(self) -> AdapterHealth:
        # `None` until the first `listen()` builds one. Reported as NOT
        # connected rather than as an error: before the listener exists there
        # genuinely is no Gateway, and that is the honest answer.
        listener = self._listener
        last = listener.last_event_at if listener is not None else None
        return AdapterHealth(
            platform=self.platform,
            connected=listener.connected if listener is not None else False,
            last_event_age_seconds=None if last is None else time.monotonic() - last,
        )
