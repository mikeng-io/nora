"""Read all visible guilds because activity is room-scoped. Discord needs the presences intent or
everyone looks offline. Voice membership alone misses online members outside voice channels. Return
None on any read error and omit keys for members the client cannot see."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Iterable
from datetime import UTC, datetime
from typing import cast

import discord

from nora.domain.activity import Activity, ActivityObservation, Availability, SourceAnswer
from nora.domain.ports import DiscordPresenceSource, DiscordPresenceState, VoicePresenceSource
from nora.platform.bridge.cache import find_members
from nora.platform.discord.adapter import DiscordAdapter

log = logging.getLogger("nora.presence")


class DiscordActivity:
    """Join the independent gateway reads, whether local or bridged."""

    source = "discord"

    def __init__(self, presence: DiscordPresenceSource | None, voice: VoicePresenceSource | None):
        self._presence = presence
        self._voice = voice

    async def observations(
        self, accounts: frozenset[str],
    ) -> AsyncIterator[ActivityObservation | SourceAnswer]:
        presence = await self._presence.presence(member_ids=accounts) if self._presence else {}
        voice = await self._voice.in_voice(member_ids=accounts) if self._voice else {}
        for asked, found in ((self._presence, presence), (self._voice, voice)):
            if asked and accounts:
                yield SourceAnswer("unavailable" if found is None else "ok")
        at = datetime.now(UTC)
        for account in sorted(accounts):
            state = (presence or {}).get(account)
            channel = (voice or {}).get(account)
            status: Availability = "unknown"
            activities = []
            if state is not None:
                if state.status in ("online", "idle", "dnd", "offline"):
                    status = cast(Availability, state.status)
                if state.game:
                    activities.append(Activity("playing", state.game))
                if state.listening:
                    activities.append(Activity("listening", state.listening))
                if state.custom_status:
                    activities.append(Activity("custom", state.custom_status))
            if channel:
                # Neither voice transport proves the guild. Keep channel names out of shared heads.
                activities.append(Activity("voice", "Voice", channel.channel_id))
            if (self._presence and state is None) or voice is None:
                yield ActivityObservation(self.source, account, at, "unavailable")
            else:
                yield ActivityObservation(self.source, account, at, "observed",
                                          status, tuple(activities))


class DiscordPresence:
    """Satisfies `nora.domain.ports.DiscordPresenceSource`. NEVER raises."""

    def __init__(self, *, adapter: DiscordAdapter) -> None:
        self._adapter = adapter

    async def presence(
        self, *, member_ids: frozenset[str],
    ) -> dict[str, DiscordPresenceState] | None:
        """Live per-member presence for `member_ids`, keyed by Discord user
        id. None when the gateway is not connected or the scan failed; a member
        the client cannot see is simply absent."""
        if not member_ids:
            return {}
        try:
            return self._scan(member_ids=member_ids)
        except Exception:
            log.exception("discord presence scan failed")
            return None

    def _scan(
        self, *, member_ids: frozenset[str],
    ) -> dict[str, DiscordPresenceState] | None:
        client = self._adapter.live_client()
        members = find_members(client, member_ids, accepts=lambda _: True)
        if members is None:
            return None
        out: dict[str, DiscordPresenceState] = {}
        for member_id, member in members.items():
            out[member_id] = DiscordPresenceState(
                status=str(member.status), **_rich_presence(member.activities),
            )
        return out


def _rich_presence(
    activities: Iterable[
        discord.Activity | discord.Game | discord.CustomActivity
        | discord.Streaming | discord.Spotify
    ] | None,
) -> dict[str, str | None]:
    """Extract game and listening details from the member's activities."""
    game: str | None = None
    listening: str | None = None
    custom: str | None = None
    for act in activities or ():
        if isinstance(act, discord.Game) or act.type == discord.ActivityType.playing:
            if game is None:
                game = act.name
        elif isinstance(act, discord.Spotify):
            if listening is None:
                listening = act.title
        elif isinstance(act, discord.CustomActivity):
            if custom is None:
                custom = act.name
        elif (listening is None
                and getattr(act, "type", None) == discord.ActivityType.listening):
            listening = act.name
    return {"game": game, "listening": listening, "custom_status": custom}
