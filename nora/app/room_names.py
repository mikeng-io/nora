"""What the web app calls a room: the name its platform shows, as last seen, else the policy label.

Nora's own prompts call a room by its label and never read this."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Mapping

from nora.domain.ports import Roster, RosterSource
from nora.domain.resource_registry import Conversation, fold_room_name
from nora.infra.sql.room_names import SqlRoomNames
from nora.obs.tracing import failed, poll_span
from nora.policy import Policy

log = logging.getLogger("nora.app.room_names")

#: How old the names held here may be, in seconds.
FRESH_SECONDS = 30.0
#: How often every room's members are read though nobody asked, in seconds.
READ_ROOMS_SECONDS = 6 * 3600.0
#: The pause between two rooms of that round, in seconds.
BETWEEN_ROOMS_SECONDS = 2.0
_LONGEST_NAME = 200
_DISCORD = "discord"


class NamingRoster:
    """A `RosterSource` keeping what the platform calls the room it read, and its server. A name
    that could not be kept changes nothing of the read, and is tried again at the next."""

    def __init__(self, source: RosterSource, *, store: SqlRoomNames) -> None:
        self.platform = source.platform
        self._source, self._store = source, store
        self._kept: dict[str, str] = {}

    async def roster(self, *, conversation_id: str) -> Roster:
        roster = await self._source.roster(conversation_id=conversation_id)
        told = {conversation_id: roster.room_name}
        if self.platform == _DISCORD:
            told[conversation_id.partition("/")[0]] = roster.server_name
        said = ((chat, " ".join(name.split())[:_LONGEST_NAME]) for chat, name in told.items())
        new = {chat: name for chat, name in said if name and self._kept.get(chat) != name}
        try:
            await self._store.record(self.platform, new)
        except Exception as exc:  # noqa: BLE001 — a name is only shown, never decided by
            log.warning("a room's name was not kept (%s)", type(exc).__name__)
        else:
            self._kept |= new
        return roster


class RoomRounds:
    """Reads the members of every room now and then, so that the name and the member list of a
    room where nobody calls Nora are known too."""

    def __init__(
        self, policy: Policy, rosters: Mapping[str, RosterSource], *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._policy, self._rosters, self._sleep = policy, rosters, sleep

    async def run(self) -> None:
        while True:
            with poll_span("rooms.read"):
                await self.once()
            await self._sleep(READ_ROOMS_SECONDS)

    async def once(self) -> None:
        """One round. A server is read once, through one channel, for its list is one."""
        read: set[tuple[str, str]] = set()
        for room in self._policy.rooms():
            source = self._rosters.get(room.platform)
            chat = room.primary_id or min(room.ids, default="")
            whole = chat.partition("/")[0] if room.platform == _DISCORD else chat
            if source is None or not chat or (room.platform, whole) in read:
                continue
            read.add((room.platform, whole))
            try:
                await source.roster(conversation_id=chat)
            except Exception as exc:  # noqa: BLE001 — the other rooms are still read
                log.warning("a room's members were not read (%s)", type(exc).__name__)
                failed("roster_unread")
            await self._sleep(BETWEEN_ROOMS_SECONDS)


class RoomNames:
    """Names a room by one rule for every read of the public door. Callable as the reads' room
    label: "" for a room no policy entry admits, whoever asks."""

    def __init__(
        self, policy: Policy, kept: SqlRoomNames, *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._policy, self._kept, self._clock = policy, kept, clock
        self._seen: Mapping[tuple[str, str], str] = {}
        self._until = float("-inf")

    async def refresh(self) -> None:
        """Read the names again once they are old. A failed read keeps what was held."""
        if self._clock() < self._until:
            return
        try:
            self._seen = await self._kept.last_seen()
        except Exception as exc:  # noqa: BLE001 — a room keeps the name it had
            log.warning("room names unavailable (%s)", type(exc).__name__)
            return
        self._until = self._clock() + FRESH_SECONDS

    def __call__(self, platform: str, conversation_id: str) -> str:
        """A room's own name, on Discord as its channel is written: `#general`."""
        room = self._policy.conversation(platform, conversation_id)
        if room is None:
            return ""
        own = room.channel_name or room.label if room.discovered else self._held(room)
        if platform != _DISCORD or not own:
            return own or room.label
        if room.discovered and room.channel_name and self._has_twin(room):
            own = room.label
        return own if room.voice or own.startswith("#") else f"#{own}"

    def server(self, platform: str, conversation_id: str) -> str:
        """The name of the server a room is in, "" for a room in none. A server's own id works."""
        if platform != _DISCORD:
            return ""
        guild_id = conversation_id.partition("/")[0]
        return self._seen.get((platform, guild_id), "") or next(
            (entry.label for entry in self._policy.conversations
             if entry.platform == platform and entry.guild == guild_id), "")

    def _held(self, room: Conversation) -> str:
        ids = (room.primary_id, *sorted(room.ids))
        return next((name for cid in ids if (name := self._seen.get((room.platform, cid)))), "")

    def _has_twin(self, room: Conversation) -> bool:
        """Whether another channel of the same server has this name too."""
        server, name = room.primary_id.partition("/")[0], fold_room_name(room.channel_name)
        return any(
            other.primary_id != room.primary_id and other.primary_id.startswith(f"{server}/")
            and fold_room_name(other.channel_name or other.label) == name
            for other in self._policy.rooms() if other.platform == room.platform)
