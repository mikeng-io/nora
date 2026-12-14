"""Resolve room channels from the live cache or a fixed snapshot. Between attempts there is no
client, so report unavailable instead of returning stale channels."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, TypeGuard

import discord

# Include text, announcement and forum or media parents in server expansion. Voice is a surface of
# a room, and a thread belongs to its parent's room, so neither is a room of its own.
_ROOM_CHANNEL_TYPES = frozenset({0, 5, 15, 16})


def _type_value(channel: Any) -> int | None:
    t = getattr(channel, "type", None)
    value = getattr(t, "value", t)
    return value if isinstance(value, int) else None


def is_voice_channel(channel: Any) -> TypeGuard[discord.VoiceChannel]:
    """Accept channel type 2 as the structural fallback for Discord voice objects; stage channels
    stay excluded."""
    if isinstance(channel, discord.VoiceChannel):
        return True
    return _type_value(channel) == 2


class ClientChannelDirectory:
    """The live `ChannelDirectory`, reading the connected client's cache."""

    def __init__(self, client_getter: Callable[[], Any]) -> None:
        self._client_getter = client_getter

    def guild_channels(self, *, guild_id: str) -> Mapping[str, str] | None:
        client = self._client_getter()
        if client is None:
            return None
        try:
            guild = client.get_guild(int(guild_id))
        except (TypeError, ValueError):
            return None
        if guild is None:
            return None
        return {
            str(ch.id): ch.name
            for ch in guild.channels
            if _type_value(ch) in _ROOM_CHANNEL_TYPES
            and getattr(ch, "name", None)
        }

    def parent_channel(self, *, channel_id: str) -> str | None:
        client = self._client_getter()
        if client is None:
            return None
        try:
            channel = client.get_channel(int(channel_id))
        except (TypeError, ValueError):
            return None
        if channel is None:
            return None
        parent = getattr(channel, "parent_id", None)
        return str(parent) if parent is not None else None


class StaticChannelDirectory:
    """Represent fixed guild room-channel snapshots for callers without a live client. A guild it
    was not given is None, never an empty map."""

    def __init__(
        self,
        channels: Mapping[str, Mapping[str, str]] | None = None,
        threads: Mapping[str, str] | None = None,
    ) -> None:
        self._channels = channels or {}
        self._threads = threads or {}

    def guild_channels(self, *, guild_id: str) -> Mapping[str, str] | None:
        return self._channels.get(guild_id)

    def parent_channel(self, *, channel_id: str) -> str | None:
        return self._threads.get(channel_id)
