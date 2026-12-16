"""Share admission across joins, music and tools. Require the caller in voice in an allowed guild
because individual channel lists cannot stay current. Room policy still determines who can trigger a
turn."""

from __future__ import annotations

from typing import Literal

VoiceJoinDecision = Literal["ok", "not_in_voice", "not_in_allowed_guild"]


def voice_join_decision(
    *,
    is_member: bool,
    guild_id: str,
    caller_channel_id: str | None,
    allowed_guilds: frozenset[str],
) -> VoiceJoinDecision:
    """Accept only members currently in voice in an allowed guild. Missing membership and absent
    voice both yield not_in_voice. `caller_channel_id` proves the caller is in voice; the guild,
    not the channel, decides admission."""
    if not is_member or caller_channel_id is None:
        return "not_in_voice"
    if guild_id not in allowed_guilds:
        return "not_in_allowed_guild"
    return "ok"
