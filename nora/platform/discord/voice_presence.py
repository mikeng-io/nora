"""`DiscordVoicePresence` — the `VoicePresenceSource` port's real
implementation. Answers "who is in a voice channel
right now" from the LIVE client's guild cache — the same `member.voice`
read `DiscordMusicToolBridge` makes before joining, pointed at every guild
the client can see instead of one conversation's guild, because the
`activity_read` question is room-scoped, not channel-scoped.

Zero new intents: `voice_states` is already in `Intents.default()`
(`adapter.py`), which is what keeps `member.voice` populated. Voice
membership answers ONLY the narrow "who is in which voice channel"
question — it does not stand in for "Discord online"; per-person status +
rich presence is `discord_presence.py`'s read, behind the `presences` intent.

NEVER raises — matches `TrackSource`/`WeatherProvider`'s discipline
(`nora/domain/ports.py`): no live client, a guild-cache miss, or anything
discord.py throws mid-scan is `None` — the WHOLE READ unavailable (R-5) —
and a member simply not in a voice channel is an ABSENT KEY, their
`nothing_found`. The two never share a shape.
"""

from __future__ import annotations

import logging

from nora.domain.ports import VoiceChannelRef
from nora.platform.bridge.cache import find_members
from nora.platform.discord.adapter import DiscordAdapter
from nora.platform.discord.channels import is_voice_channel

log = logging.getLogger("nora.voice")


class DiscordVoicePresence:
    """Satisfies `nora.domain.ports.VoicePresenceSource`. NEVER raises."""

    def __init__(self, *, adapter: DiscordAdapter) -> None:
        self._adapter = adapter

    async def in_voice(
        self, *, member_ids: frozenset[str],
    ) -> dict[str, VoiceChannelRef] | None:
        """Live voice memberships for `member_ids`, keyed by Discord user
        id. None when there is no live client or the scan failed; a member
        not in any voice channel is simply absent."""
        if not member_ids:
            return {}
        try:
            return self._scan(member_ids=member_ids)
        except Exception:  # the never-raises backstop (R-5)
            log.exception("voice presence scan failed")
            return None

    def _scan(self, *, member_ids: frozenset[str]) -> dict[str, VoiceChannelRef] | None:
        client = self._adapter.current_client()
        members = find_members(
            client, member_ids,
            accepts=lambda member: (
                member.voice is not None and is_voice_channel(member.voice.channel)
            ),
        )
        if members is None:
            return None
        out: dict[str, VoiceChannelRef] = {}
        for member_id, member in members.items():
            channel = member.voice.channel
            out[member_id] = VoiceChannelRef(
                channel_id=str(channel.id), channel_name=channel.name,
            )
        return out
