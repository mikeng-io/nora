"""Resolve room channels from the live cache or a fixed snapshot. Between attempts there is no
client, so report unavailable instead of returning stale channels."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Literal, TypeGuard
from weakref import WeakValueDictionary

import aiohttp
import discord

# Include text, announcement and forum or media parents in server expansion. Voice is a surface of
# a room, and a thread belongs to its parent's room, so neither is a room of its own.
_ROOM_CHANNEL_TYPES = frozenset({0, 5, 15, 16})
# Announcement (10), public (11) and private (12) threads; a forum post is a public thread.
_THREAD_TYPES = frozenset({10, 11, 12})
_PRIVATE_THREAD = 12
# A thread's type and parent never change, so a known one stays true; past this the memo clears.
_MAX_KNOWN = 4096
_FETCH_SECONDS = 5.0

#: Why a thread was refused: the `reason` label of `nora_discord_thread_refusals_total`.
ThreadRefusal = Literal["private", "unknown"]


@dataclass(frozen=True)
class Placement:
    """Where a channel's events belong: its own room, or an open thread's parent room. `refused`
    says why nothing from it may be captured, sent or read: a private thread has a smaller audience
    than its room, and a thread whose privacy cannot be read is treated as one."""

    parent: str | None = None
    refused: ThreadRefusal | None = None


def placement_of(channel: Any) -> Placement | None:
    """Decide from the channel's own type; None when it carries none, as an uncached channel."""
    kind = _type_value(channel) if channel is not None else None
    if kind is None:
        return None
    if kind == _PRIVATE_THREAD:
        return Placement(refused="private")
    if kind not in _THREAD_TYPES:
        return Placement()
    parent = getattr(channel, "parent_id", None)
    return Placement(refused="unknown") if parent is None else Placement(parent=str(parent))


def event_channel(kind: str, payload: Any) -> tuple[Any, Any, Any] | None:
    """The guild id, channel id and any typed channel object of a channel-scoped observation;
    None for a guild-scoped one, such as a member or scheduled-event change."""
    if kind in ("poll_vote_add", "poll_vote_remove", "reaction_clear_all", "reaction_clear_emoji"):
        return getattr(payload, "guild_id", None), getattr(payload, "channel_id", None), None
    if kind in ("pins_update", "thread_create"):
        channel = payload[0] if kind == "pins_update" else payload
        guild = getattr(getattr(channel, "guild", None), "id", None)
        return guild, getattr(channel, "id", None), channel
    if kind in ("thread_update", "thread_delete"):
        # Raw thread events carry the thread's own type and parent, so no cache is needed.
        typed = SimpleNamespace(id=getattr(payload, "thread_id", None),
                                type=getattr(payload, "thread_type", None),
                                parent_id=getattr(payload, "parent_id", None))
        return getattr(payload, "guild_id", None), typed.id, typed
    return None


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
        self._known: dict[str, Any] = {}   # threads seen or fetched
        self._lookups: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    async def resolve(self, *, channel_id: str) -> Any | None:
        """The channel from memory or the cache, else from Discord, so a public thread outside the
        cache, or during a reconnect, still resolves. None when nothing answers."""
        if (known := self._known.get(channel_id)) is not None:
            return known
        client = self._client_getter()
        if client is None or not channel_id.isdigit():
            return None
        if (cached := client.get_channel(int(channel_id))) is not None:
            return cached
        # One lookup per thread at a time, first come first served, so an edit that arrives during
        # its message's lookup waits behind it.
        async with self._lookups.setdefault(channel_id, asyncio.Lock()):
            return self._known.get(channel_id) or await self._fetch(client, channel_id)

    async def _fetch(self, client: Any, channel_id: str) -> Any | None:
        try:
            async with asyncio.timeout(_FETCH_SECONDS):
                fetched = await client.fetch_channel(int(channel_id))
        except (discord.DiscordException, aiohttp.ClientError, OSError):   # a timeout is an OSError
            return None
        self._remember(channel_id, fetched)
        return fetched

    def _remember(self, channel_id: str, channel: Any) -> None:
        if len(self._known) >= _MAX_KNOWN:
            self._known.clear()
        self._known[channel_id] = channel

    async def place(self, *, channel_id: str, channel: Any = None, room: bool = False) -> Placement:
        """Place an event, command or effect: by its channel's own type, else as a room when `room`
        says its id is an admitted room (a room is never a thread), else by the resolved channel."""
        found = placement_of(channel)
        if found is None and room:
            return Placement()
        if found is not None and found != Placement():
            self._remember(channel_id, channel)   # so a reply still finds it during a reconnect
        return (found or placement_of(await self.resolve(channel_id=channel_id))
                or Placement(refused="unknown"))

    async def place_message(self, message: Any, *, room: bool = False) -> Placement:
        """Place a message; one from a thread the cache missed is given the resolved channel, so
        parsing files it under the thread's parent room."""
        channel = getattr(message, "channel", None)
        channel_id = str(getattr(channel, "id", ""))
        found = await self.place(channel_id=channel_id, channel=channel, room=room)
        if found.parent is not None and getattr(channel, "parent_id", None) is None:
            message.channel = await self.resolve(channel_id=channel_id)
        return found

    def guild_threads(self, *, guild_id: str) -> dict[str, str]:
        """Open threads of a guild mapped to their parent channel; private threads are left out."""
        client = self._client_getter()
        guild = client.get_guild(int(guild_id)) if client and guild_id.isdigit() else None
        return {
            str(t.id): place.parent
            for t in getattr(guild, "threads", ()) or ()
            if (place := placement_of(t)) is not None and place.parent is not None
        }

    def guild_channels(self, *, guild_id: str) -> Mapping[str, str] | None:
        client = self._client_getter()
        if client is None:
            return None
        try:
            guild = client.get_guild(int(guild_id))
        except (TypeError, ValueError):
            return None
        if guild is None or guild.unavailable:
            # Until Discord has sent the server, its channels are missing here, not gone.
            return None
        return {
            str(ch.id): ch.name
            for ch in guild.channels
            if _type_value(ch) in _ROOM_CHANNEL_TYPES
            and getattr(ch, "name", None)
        }

    def guild_categories(self, *, guild_id: str) -> Mapping[str, str] | None:
        rooms = self.guild_channels(guild_id=guild_id)
        if rooms is None:
            return None
        return {
            str(ch.id): category.name
            for ch in self._client_getter().get_guild(int(guild_id)).channels
            if str(ch.id) in rooms and (category := getattr(ch, "category", None)) is not None
        }

    def listing_age(self, *, guild_id: str) -> float:
        return 0.0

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
        categories: Mapping[str, Mapping[str, str]] | None = None,
    ) -> None:
        self._channels = channels or {}
        self._categories = categories or {}
        self._threads = threads or {}

    def guild_channels(self, *, guild_id: str) -> Mapping[str, str] | None:
        return self._channels.get(guild_id)

    def guild_categories(self, *, guild_id: str) -> Mapping[str, str] | None:
        return self._categories.get(guild_id)

    def listing_age(self, *, guild_id: str) -> float:
        return 0.0

    def parent_channel(self, *, channel_id: str) -> str | None:
        return self._threads.get(channel_id)
