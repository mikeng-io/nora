"""Resolve current voice membership from the live client because normalized messages lack it. Reuse
slash command join and playback logic. Report failures as unavailable. Never raises out of a public
method."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

import discord

from nora.domain.ports import MusicToolOutcome
from nora.infra.voice.http_controller import VoiceControllerUncertain
from nora.infra.voice.hub import VoiceControllerHub
from nora.platform.discord import music_messages as m
from nora.platform.discord.adapter import DiscordAdapter
from nora.platform.discord.channels import is_voice_channel
from nora.platform.discord.command_acts import DiscordCommandActs
from nora.platform.discord.music_commands import _connect_factory
from nora.platform.discord.music_manager import MusicPlayerManager
from nora.platform.discord.music_notify import (
    ResolveMusicChannel,
    make_notify,
    no_music_channel,
)
from nora.platform.discord.voice_gate import voice_join_decision

log = logging.getLogger("nora.music")

# Model-facing outcome notes pull their wording from the canonical message
# table, so the `note` the LLM reads and the line a channel post renders can
# never drift apart.
_UNAVAILABLE_DISCONNECTED = MusicToolOutcome(
    status="unavailable", note=m.disconnected_note(),
)
_UNAVAILABLE_NOT_IN_VOICE = MusicToolOutcome(
    status="unavailable", note=m.not_in_voice_note(),
)
_NOTHING_PLAYING = MusicToolOutcome(
    status="nothing_found", note=m.nothing_playing_line(),
)
_NOTHING_QUEUED_AT_POSITION = MusicToolOutcome(
    status="nothing_found", note=m.nothing_queued_at_position_line(),
)
#: A part of it may have been done before it failed.
_UNKNOWN = MusicToolOutcome(status="unavailable", uncertain=True)


class DiscordMusicToolBridge:
    """Satisfies `nora.domain.ports.MusicToolBridge`."""

    def __init__(
        self,
        *,
        adapter: DiscordAdapter,
        manager: MusicPlayerManager,
        hub: VoiceControllerHub | None = None,
        voice_guild_ids: frozenset[str] = frozenset(),
        resolve_music_channel: ResolveMusicChannel = no_music_channel,
        command_acts: DiscordCommandActs | None = None,
    ) -> None:
        self._adapter = adapter
        self._manager = manager
        self._hub = hub
        self._voice_guild_ids = voice_guild_ids
        self._resolve_music_channel = resolve_music_channel
        self._command_acts = command_acts

    def _guild_id(self, conversation_id: str) -> str:
        guild_id, _, _ = conversation_id.partition("/")
        return guild_id

    def _member_voice_channel(
        self, conversation_id: str, sender_ids: frozenset[str],
    ) -> discord.VoiceChannel | None:
        """Return None when live membership cannot establish a channel for a new session."""
        client = self._adapter.current_client()
        if client is None:
            return None
        try:
            guild = client.get_guild(int(self._guild_id(conversation_id)))
        except ValueError:
            return None  # conversation_id wasn't Discord-shaped at all
        if guild is None:
            return None
        # Try every mapped account: only the platform knows which one is sitting in voice now.
        for sender_id in sender_ids:
            try:
                member = guild.get_member(int(sender_id))
            except ValueError:
                continue
            if member is None or member.voice is None:
                continue
            channel = member.voice.channel
            if is_voice_channel(channel):
                return channel
        return None

    def _notify(self, conversation_id: str):
        """Route through the guild's configured channel with the request room as fallback."""
        guild_id, _, channel_id = conversation_id.partition("/")
        return make_notify(
            client=self._adapter.current_client,
            guild_id=guild_id,
            fallback_channel_id=channel_id or None,
            resolve_music_channel=self._resolve_music_channel,
            command_acts=self._command_acts,
        )

    async def play(
        self, *, conversation_id: str, sender_ids: frozenset[str], query_or_url: str,
    ) -> MusicToolOutcome:
        client = self._adapter.current_client()
        if client is None:
            return _UNAVAILABLE_DISCONNECTED
        guild_id = self._guild_id(conversation_id)
        channel = self._member_voice_channel(conversation_id, sender_ids)
        connect = None
        voice_channel_id = None
        if channel is not None:
            # Match slash command admission for new joins. Existing sessions require no join.
            decision = voice_join_decision(
                is_member=True,  # the channel came from a guild member lookup
                guild_id=guild_id, caller_channel_id=str(channel.id),
                allowed_guilds=self._voice_guild_ids,
            )
            if decision == "ok":
                connect = _connect_factory(self._hub, guild_id, str(channel.id))
                voice_channel_id = str(channel.id)
            elif await self._manager.status(guild_id) is None:
                return MusicToolOutcome(
                    status="unavailable", note=m.not_in_allowed_guild_note(),
                )
        _, _, notify_channel_id = conversation_id.partition("/")
        # Any mapped account suffices for queue credit because this choice grants no voice access.
        requested_by = next(iter(sender_ids), "")
        try:
            outcome = await self._manager.play(
                guild_id=guild_id, query_or_url=query_or_url, requested_by=requested_by,
                added_at=datetime.now(UTC), connect=connect, notify=self._notify(conversation_id),
                voice_channel_id=voice_channel_id,
                notify_channel_id=notify_channel_id or None,
            )
        except VoiceControllerUncertain:
            log.warning("music_play for guild %s has no known end", guild_id)
            return _UNKNOWN
        except Exception:
            log.exception("agent tool music_play failed for guild %s", guild_id)
            # Without a session the join failed, before anything was queued; with one the song may
            # be in the queue already.
            return _UNKNOWN if self._manager.has_session(guild_id) else MusicToolOutcome(
                status="unavailable", note=m.join_failed_note())
        if outcome is None:
            return _UNAVAILABLE_NOT_IN_VOICE
        if outcome.status == "nothing_found":
            return MusicToolOutcome(status="nothing_found", note=m.nothing_found_line())
        if outcome.track is None:
            # It was found, and the connection to play it on was lost with the session.
            return MusicToolOutcome(status="unavailable", note=m.join_failed_note())
        return MusicToolOutcome(
            status="ok", title=outcome.track.title, url=outcome.track.url,
            queued=outcome.status == "queued",
        )

    async def skip(self, *, conversation_id: str) -> MusicToolOutcome:
        try:
            skipped = await self._manager.skip(self._guild_id(conversation_id))
        except Exception:
            log.exception("agent tool skip failed for %s", conversation_id)
            return _UNKNOWN
        if skipped is None:
            return _NOTHING_PLAYING
        return MusicToolOutcome(status="ok", title=skipped.title, url=skipped.url)

    async def top(self, *, conversation_id: str, position: int) -> MusicToolOutcome:
        try:
            moved = await self._manager.top(self._guild_id(conversation_id), position)
        except Exception:
            log.exception("agent tool top failed for %s", conversation_id)
            return _UNKNOWN
        if moved is None:
            return _NOTHING_QUEUED_AT_POSITION
        return MusicToolOutcome(status="ok", title=moved.title, url=moved.url)

    async def stop(self, *, conversation_id: str) -> MusicToolOutcome:
        guild_id = self._guild_id(conversation_id)
        try:
            if await self._manager.status(guild_id) is None:
                return _NOTHING_PLAYING
            await self._manager.stop(guild_id)
        except Exception:
            log.exception("agent tool stop failed for guild %s", guild_id)
            return _UNKNOWN
        return MusicToolOutcome(status="ok")

    async def status(self, *, conversation_id: str) -> MusicToolOutcome:
        status = await self._manager.status(self._guild_id(conversation_id))
        if status is None or status.now_playing is None:
            return _NOTHING_PLAYING
        return MusicToolOutcome(
            status="ok", title=status.now_playing.title, url=status.now_playing.url,
        )

    async def set_volume(
        self, *, conversation_id: str, percent: int,
    ) -> MusicToolOutcome:
        """Distinguish no session from a rejected volume change, as slash commands do."""
        try:
            result = await self._manager.set_volume(
                self._guild_id(conversation_id), percent / 100.0,
            )
        except Exception:
            log.exception("agent tool set_volume failed for guild %s", conversation_id)
            return _UNAVAILABLE_DISCONNECTED
        if result is None:
            return _NOTHING_PLAYING
        if not result:
            # False can mean an invalid value or concurrent teardown. Only None establishes an
            # absent session.
            return MusicToolOutcome(
                status="unavailable", note=m.volume_out_of_range_line(),
            )
        return MusicToolOutcome(status="ok", note=m.volume_line(percent))
