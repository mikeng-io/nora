"""Read every visible guild because activity is room-scoped. Default voice_states supplies
membership, which cannot establish online status. Return None on any read error and omit keys for
members outside voice channels."""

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
        id. None when the gateway is not connected or the scan failed; a member
        not in any voice channel is simply absent."""
        if not member_ids:
            return {}
        try:
            return self._scan(member_ids=member_ids)
        except Exception:
            log.exception("voice presence scan failed")
            return None

    def _scan(self, *, member_ids: frozenset[str]) -> dict[str, VoiceChannelRef] | None:
        client = self._adapter.live_client()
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
