"""What the Discord bridge can say of its servers, from what the connected client holds. A client
that cannot be read, or holds a server only in part, is unavailable, never empty."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, get_args

from nora.platform.bridge.contract import (
    NoSuchThingError,
    OwnAccountItem,
    PlatformActivityItem,
    PlatformActivityQuery,
    PlatformMemberItem,
    PlatformMembersQuery,
    PlatformRoomItem,
    PlatformRoomsQuery,
    PlatformServer,
)
from nora.platform.discord.channels import ClientChannelDirectory, placement_of
from nora.platform.discord.discord_presence import DiscordPresence
from nora.platform.discord.mention_resolve import member_names
from nora.platform.discord.voice_presence import DiscordVoicePresence
from nora.web.v1 import RoomRef

_STATES = frozenset(
    state for half in get_args(PlatformActivityItem.model_fields["state"].annotation)
    for state in get_args(half))


def _halves(room: str) -> tuple[str, str]:
    """The server and the channel of a room's id."""
    server, _, channel = room.partition("/")
    if not (server.isdecimal() and server.isascii() and channel.isdecimal() and channel.isascii()):
        raise NoSuchThingError("no such room")
    return server, channel


class DiscordReads:
    """`BridgeReads` over the bridge's client. `account` is Nora's id and handle, None before the
    gateway told them; `member_rows` a server's whole list and `readers` who of it may read a room,
    each None unless it is held whole."""

    def __init__(
        self, *, client: Callable[[], Any], account: Callable[[], tuple[str, str | None] | None],
        member_rows: Callable[[str], list[dict] | None],
        readers: Callable[[str], frozenset[str] | None], channels: ClientChannelDirectory,
        presence: DiscordPresence, voice: DiscordVoicePresence,
    ) -> None:
        self._client, self._account, self._member_rows = client, account, member_rows
        self._readers = readers
        self._channels, self._presence, self._voice = channels, presence, voice

    async def own_accounts(self) -> Sequence[OwnAccountItem] | None:
        account = self._account()
        if account is None:
            return None
        return [OwnAccountItem(id=account[0], name=account[1], accounts=[account[0]])]

    def _server(self, guild_id: str) -> PlatformServer | None:
        """A server the client holds; until Discord has sent it, it is missing here, not gone."""
        client = self._client()
        guild = client.get_guild(int(guild_id)) if client is not None else None
        if guild is None or guild.unavailable:
            return None
        return PlatformServer(id=guild_id, name=getattr(guild, "name", None) or None)

    async def rooms(self, query: PlatformRoomsQuery) -> Sequence[PlatformRoomItem] | None:
        if query.room is not None:
            return self._room(*_halves(query.room))
        guild_id = str(query.within)
        if not (guild_id.isdecimal() and guild_id.isascii()):
            raise NoSuchThingError("no such server")
        client = self._client()
        if (client is not None and self._account() is not None
                and client.get_guild(int(guild_id)) is None):
            # The gateway names every server she is in as it opens, one it cannot show yet too.
            raise NoSuchThingError("no such server")
        server = self._server(guild_id)
        names = self._channels.guild_channels(guild_id=guild_id)
        if server is None or names is None:
            return None
        headings = self._channels.guild_categories(guild_id=guild_id) or {}
        threads: dict[str, list[str]] = {}
        for thread, parent in self._channels.guild_threads(guild_id=guild_id).items():
            threads.setdefault(parent, []).append(thread)
        return [
            PlatformRoomItem(
                id=f"{guild_id}/{channel}", name=name, server=server,
                category=headings.get(channel), threads=sorted(threads.get(channel, ())))
            for channel, name in names.items()]

    def _room(self, guild_id: str, channel_id: str) -> Sequence[PlatformRoomItem] | None:
        server = self._server(guild_id)
        if server is None:
            return None
        channel = self._client().get_channel(int(channel_id))
        placed = None if channel is None else placement_of(channel)
        # A private thread is never read, not even its name.
        if channel is None or getattr(placed, "refused", None) is not None or (
                str(getattr(getattr(channel, "guild", None), "id", "")) != guild_id):
            raise NoSuchThingError("no such room")
        return [PlatformRoomItem(
            id=f"{guild_id}/{channel_id}", name=getattr(channel, "name", None) or None,
            server=server)]

    async def members(self, query: PlatformMembersQuery) -> Sequence[PlatformMemberItem] | None:
        """The members of the server. Asked of a room, each says whether they may read it."""
        guild_id = _halves(query.room)[0] if query.room is not None else str(query.within)
        rows = self._member_rows(guild_id)
        readers = None if query.room is None else self._readers(query.room)
        if rows is None or (query.room is not None and readers is None):
            return None
        told = []
        for row in rows:
            user, names = row["user"], member_names(row)
            told.append(PlatformMemberItem(
                id=user["id"], name=names[0] if names else None, names=list(names),
                accounts=[user["id"]], bot=bool(user["bot"] or user["system"]),
                in_room=None if readers is None else user["id"] in readers))
        return told

    async def activity(self, query: PlatformActivityQuery) -> Sequence[PlatformActivityItem] | None:
        people = frozenset(query.people)
        if query.kind == "online":
            states = await self._presence.presence(member_ids=people)
            return None if states is None else [
                PlatformActivityItem.model_validate({
                    "id": account, "kind": "online", "game": state.game,
                    "listening": state.listening, "custom_status": state.custom_status,
                    "state": state.status if state.status in _STATES else None})
                for account, state in states.items()]
        rooms = await self._voice.in_voice(member_ids=people)
        return None if rooms is None else [
            PlatformActivityItem(id=account, kind="in_voice", room=RoomRef(
                id=self._room_id(ref.channel_id), name=ref.channel_name))
            for account, ref in rooms.items()]

    def _room_id(self, channel_id: str) -> str:
        channel = self._client().get_channel(int(channel_id)) if channel_id.isdecimal() else None
        guild_id = getattr(getattr(channel, "guild", None), "id", None)
        return channel_id if guild_id is None else f"{guild_id}/{channel_id}"
