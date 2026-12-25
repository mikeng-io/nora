"""One voice session for each server, shared by the player, by speech and by what the controllers
report, because all of them speak of the one connection a server has."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable, Mapping
from enum import StrEnum

from nora.domain.playback_liveness import PlaybackReading
from nora.infra.voice.http_controller import (
    HttpVoiceSession,
    RunEnded,
    VoiceConnection,
    VoiceControllerClient,
    VoiceControllerError,
    VoiceControllerRefused,
    VoiceControllerUnavailable,
    VoiceControllerUncertain,
)

log = logging.getLogger("nora.infra.voice")

#: A controller that is asked in passing answers at once or is as good as away.
_FIND_SECONDS = 2.0


class Spoken(StrEnum):
    """What became of a spoken reply: only one that was surely not said may be told otherwise."""

    SAID = "said"
    NOT_SAID = "not_said"
    UNKNOWN = "unknown"


class VoiceControllerHub:
    def __init__(self, clients: Mapping[str, VoiceControllerClient]) -> None:
        # By server, because a bot has one voice connection in each, whoever controls several.
        self._clients = dict(clients)
        self._sessions: dict[str, HttpVoiceSession] = {}
        # Each server's events are counted by its own controller, from one.
        self._last_event: dict[str, int] = {}
        #: Whether the connections there were at the start have been taken up, so that what a
        #: controller reports can be held against them.
        self.adopted = not self._clients

    @property
    def guild_ids(self) -> frozenset[str]:
        """The guilds a controller exists for — the join allow-list."""
        return frozenset(self._clients)

    def _client_for(self, guild_id: str) -> VoiceControllerClient:
        client = self._clients.get(guild_id)
        if client is None:
            raise VoiceControllerUnavailable(
                f"no audio-controller is configured for guild {guild_id} "
                "([speech.tts] sidecars)"
            )
        return client

    async def join(self, guild_id: str, channel_id: str) -> HttpVoiceSession:
        """The session in this very channel: the one there is, the controller's own connection, or
        a new one. A connection in another channel is refused, as playing there while speech is
        recorded here would be wrong for both."""
        cached = await self.checked(guild_id)
        if cached is not None:
            if cached.room == channel_id:
                return cached
            raise VoiceControllerRefused("connected_elsewhere")
        client = self._client_for(guild_id)
        connection = await client.connection(guild_id)
        if not connection.connected:
            try:
                await client.submit("join", guild_id, connection.run, room=channel_id)
            except (RunEnded, VoiceControllerUncertain):
                # Somebody else's join or leave came between, or nobody knows: the controller says
                # below what there is now.
                log.info("voice join for guild %s: asking what there is now", guild_id)
            connection = await client.connection(guild_id)
        if not connection.connected:
            raise VoiceControllerUnavailable("the controller did not join")
        if connection.room != channel_id:
            raise VoiceControllerRefused("connected_elsewhere")
        return self._take(guild_id, connection)

    def _take(self, guild_id: str, connection: VoiceConnection) -> HttpVoiceSession:
        """The session on this connection."""
        self._note_missed_events(guild_id, connection)
        # In the same room it comes back as itself: a player may hold it still, and goes on with it.
        session = self._sessions.get(guild_id)
        if session is not None and session.room == connection.room:
            if session.run != connection.run or session.ended:
                session.adopt(connection)
            return session
        session = HttpVoiceSession(
            self._client_for(guild_id), guild_id=guild_id, connection=connection)
        self._sessions[guild_id] = session
        return session

    async def found(self, guild_id: str) -> HttpVoiceSession | None:
        """The session there is, or one on the connection the controller holds: it may have come
        after this process, or have been away when a reply was to be said."""
        session = self.session_for(guild_id)
        if session is not None:
            return session
        try:
            async with asyncio.timeout(_FIND_SECONDS):
                connection = await self._client_for(guild_id).connection(guild_id)
        except (VoiceControllerError, TimeoutError):
            return self.session_for(guild_id)
        return self._take(guild_id, connection) if connection.connected else None

    async def checked(self, guild_id: str) -> HttpVoiceSession | None:
        """The session, after asking its controller whether the connection is still there: a
        controller that started anew has none, or has another. One that does not answer proves
        nothing, and the session stands."""
        session = self.session_for(guild_id)
        if session is None:
            return None
        try:
            connection = await self._client_for(guild_id).connection(guild_id)
        except VoiceControllerError:
            return session
        if not connection.connected:
            log.info("voice session for guild %s forgotten: its connection is gone", guild_id)
            session.ended = True
            return None
        return session if connection.run == session.run else self._take(guild_id, connection)

    def _note_missed_events(self, guild_id: str, connection: VoiceConnection) -> None:
        """Say when the controller reported more than was heard: only its own repeats close that."""
        heard = self._last_event.get(guild_id)
        if heard is not None and connection.events > heard:
            log.warning("voice events of guild %s: %d were reported and %d heard; the player may "
                        "be behind until they are sent again", guild_id, connection.events, heard)

    async def exit(self, guild_id: str) -> bool:
        """Leave the connection. False without a session, or when leaving failed; the session is
        forgotten either way, because a dead one must not be used again."""
        session = await self.found(guild_id)
        self._sessions.pop(guild_id, None)
        if session is None:
            return False
        try:
            await session.disconnect()
        except VoiceControllerError as exc:
            log.warning("voice exit for guild %s failed: %s", guild_id, exc)
            return False
        return True

    def channel_for(self, guild_id: str) -> str | None:
        """The channel this guild's session is connected to, None without one."""
        session = self.session_for(guild_id)
        return session.room if session is not None else None

    def session_for(self, guild_id: str) -> HttpVoiceSession | None:
        session = self._sessions.get(guild_id)
        return None if session is None or session.ended else session

    def drop(self, guild_id: str) -> None:
        """Drop the local session without sending exit when the controller already lost the
        connection. Named drop, not clear: clear is a store method the store-caller gate resolves.
        """
        self._sessions.pop(guild_id, None)

    async def stream_speech(self, guild_id: str, audio: bytes, media_type: str) -> Spoken:
        """Say a reply on the connection there is. One that ended meanwhile is replaced here by the
        controller's, for the next reply; this one is not said on it."""
        session = self.session_for(guild_id)
        if session is None:
            log.info("speech for guild %s dropped: no voice session", guild_id)
            return Spoken.NOT_SAID
        try:
            await session.say(audio, media_type)
        except RunEnded as exc:
            log.warning("speech for guild %s not said: its connection had ended", guild_id)
            session.ended = not await session.renew(room=session.room)
            return Spoken.NOT_SAID if exc.asked_once else Spoken.UNKNOWN
        except VoiceControllerUncertain as exc:
            log.warning("speech for guild %s may have been said: %s", guild_id, exc)
            return Spoken.UNKNOWN
        except VoiceControllerError as exc:
            log.warning("speech for guild %s not said: %s", guild_id, exc)
            return Spoken.NOT_SAID
        return Spoken.SAID

    async def read_playback(self, guild_id: str) -> PlaybackReading:
        """Report missing sessions as unreachable because absence of a connection cannot
        establish idle playback.
        """
        session = self._sessions.get(guild_id)
        if session is None:
            return PlaybackReading.unreachable()
        return await session.read_playback()

    def expected_playback_id(self, guild_id: str) -> str | None:
        session = self.session_for(guild_id)
        return session.playback_id if session is not None else None

    def generation_for(self, guild_id: str) -> str | None:
        """The run of the session. Read under the guild lock before teardown, so a late event
        cannot remove a replacement."""
        session = self.session_for(guild_id)
        return session.run if session is not None else None

    def note_event(self, guild_id: str, number: int) -> None:
        """Remember how far a server's events were heard, and say when some are missing."""
        last = self._last_event.get(guild_id)
        if last is not None and number > last + 1:
            log.warning("voice events of guild %s: %d are missing before number %d",
                        guild_id, number - last - 1, number)
        # A lower number is a controller that started anew, and counts from one again.
        self._last_event[guild_id] = number

    async def adopt_boot_voice_sessions(self, voice_guild_ids: Iterable[str]) -> None:
        """Take up the connections the controllers already hold, and make none. Without it a guild
        with no saved music would have no spoken replies after a restart."""
        for guild_id in filter(None, voice_guild_ids):
            try:
                connection = await self._client_for(guild_id).connection(guild_id)
                if not connection.connected or connection.room is None:
                    log.info("boot voice adoption for guild %s: no connection to adopt", guild_id)
                    continue
                await self.join(guild_id, connection.room)
            except Exception as exc:  # noqa: BLE001 — one server never holds up the others
                log.warning(
                    "boot voice adoption for guild %s failed: %s — will retry "
                    "on the next join/send", guild_id, exc,
                )
        self.adopted = True
