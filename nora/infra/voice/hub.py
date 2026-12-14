"""Share per-guild sessions, generation tracking and callback deduplication across requests
because all describe the same controller state.
"""

from __future__ import annotations

import logging
from collections import deque
from collections.abc import Iterable, Mapping
from typing import Any
from uuid import uuid4

from nora.domain.playback_liveness import PlaybackReading
from nora.infra.voice.http_controller import (
    GenerationConflict,
    HttpVoiceSession,
    VoiceControllerClient,
    VoiceControllerError,
    VoiceControllerNoConnection,
    VoiceControllerUnavailable,
)

log = logging.getLogger("nora.infra.voice")

#: Scale the FIFO bound by guild count because each outbox can replay 256 events and a shared
#: fixed window could evict another guild's ids mid-replay.
_EVENT_ID_BOUND_PER_GUILD = 1024


class VoiceControllerHub:
    def __init__(self, clients: Mapping[str, VoiceControllerClient]) -> None:
        # Key clients by guild because Discord limits voice connections per bot and guild even
        # when one controller serves several.
        self._clients = dict(clients)
        self._sessions: dict[str, HttpVoiceSession] = {}
        # Track the channel alongside each session because a guild cache hit can point to a
        # different channel.
        self._channels: dict[str, str] = {}
        self._seen_event_ids: deque[str] = deque()
        self._seen_event_id_set: set[str] = set()
        self._event_id_bound = _EVENT_ID_BOUND_PER_GUILD * max(len(self._clients), 1)
        # Keep sequence watermarks per guild because independent counters start at one and
        # otherwise create false gaps.
        self._last_event_seq: dict[str, int] = {}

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
        """The cached session if this guild already has one; otherwise
        `/voice/join`, adopting the controller's existing connection on a
        409 that turns out to BE the channel asked for."""
        cached = self._sessions.get(guild_id)
        if cached is not None:
            if self._channels.get(guild_id) == channel_id:
                return cached
            # Reject channel mismatches because playing in the cached channel while recording
            # the requested one breaks auto-leave and resumes in the wrong place.
            raise GenerationConflict(
                f"already connected to channel {self._channels.get(guild_id)} "
                f"in guild {guild_id}, not {channel_id}"
            )
        try:
            state = await self._client_for(guild_id).join(
                guild_id, channel_id, request_id=str(uuid4()),
            )
        except GenerationConflict:
            state = await self._adopt_existing(guild_id, channel_id)
        session = self._build_session(guild_id, state)
        self._sessions[guild_id] = session
        # The channel the controller reports, not the one asked for: an
        # adopted 409 lands on whatever it was already connected to.
        reported = state.get("channel_id")
        self._channels[guild_id] = (
            reported if isinstance(reported, str) and reported else channel_id
        )
        return session

    async def _adopt_existing(self, guild_id: str, channel_id: str) -> dict[str, Any]:
        """Adopt only a live connection to the requested channel after a join conflict."""
        status = await self._client_for(guild_id).status(guild_id)
        if status.get("voice") == "connected" and status.get("channel_id") == channel_id:
            log.info(
                "voice join for guild %s: adopting the controller's existing "
                "connection (channel %s)", guild_id, channel_id,
            )
            self._warn_on_event_seq_gap(guild_id, status)
            return status
        raise GenerationConflict(
            f"controller is connected elsewhere "
            f"(voice={status.get('voice')!r}, channel_id={status.get('channel_id')!r})"
        )

    def _warn_on_event_seq_gap(self, guild_id: str, status: dict[str, Any]) -> None:
        """Warn on sequence gaps because only outbox replay can complete missed transitions."""
        controller_seq = status.get("last_event_seq")
        # THIS guild's bookmark against THIS guild's controller — each mints
        # its own sequence, so comparing across guilds would compare two
        # unrelated counters (see `_last_event_seq`).
        consumed = self._last_event_seq.get(guild_id)
        if (
            not isinstance(controller_seq, int) or isinstance(controller_seq, bool)
            or consumed is None
            or controller_seq <= consumed
        ):
            return
        log.warning(
            "voice event gap for guild %s: controller last_event_seq=%d but nora "
            "last consumed %d — %d event(s) were emitted while nora was not "
            "consuming; music state may be stale until the outbox re-delivers",
            guild_id, controller_seq, consumed, controller_seq - consumed,
        )

    def _build_session(self, guild_id: str, state: dict[str, Any]) -> HttpVoiceSession:
        generation = state.get("generation")
        if not isinstance(generation, str) or not generation:
            raise VoiceControllerUnavailable(
                "join succeeded but the state snapshot carries no generation"
            )
        session = HttpVoiceSession(
            self._client_for(guild_id), guild_id=guild_id, generation=generation,
        )
        playback_id = state.get("playback_id")
        session.playback_id = playback_id if isinstance(playback_id, str) else None
        return session

    async def exit(self, guild_id: str) -> bool:
        """Drop the cached session and exit the connection. `False` when
        there was no session, or the exit itself failed (the cache is
        dropped either way — a dead connection must not be reused)."""
        session = self._sessions.pop(guild_id, None)
        # Cleared with the session, always: a stale channel left here would
        # make the next `join` to that channel look like a cache hit for a
        # connection that no longer exists.
        self._channels.pop(guild_id, None)
        if session is None:
            return False
        try:
            await session.disconnect()
        except VoiceControllerError as exc:
            log.warning("voice exit for guild %s failed: %s", guild_id, exc)
            return False
        return True

    def channel_for(self, guild_id: str) -> str | None:
        """The channel this guild's cached session is connected to, or
        `None` — the read the bridge's `/v1/voice/{guild}` state route needs
        (`_channels` is what `join` maintains for exactly this)."""
        return self._channels.get(guild_id)

    def session_for(self, guild_id: str) -> HttpVoiceSession | None:
        return self._sessions.get(guild_id)

    def drop(self, guild_id: str) -> None:
        """Drop the local session without sending exit when the controller already lost the
        connection. Named drop, not clear: clear is a store method the store-caller gate resolves.
        """
        self._sessions.pop(guild_id, None)
        self._channels.pop(guild_id, None)

    async def stream_speech(self, guild_id: str, audio: bytes, media_type: str) -> bool:
        """Return False on failed speech delivery. Discard conflicting cached generations
        because the controller no longer recognizes them.
        """
        session = self._sessions.get(guild_id)
        if session is None:
            log.info("speech for guild %s dropped: no voice session", guild_id)
            return False
        try:
            await self._client_for(guild_id).stream(
                session.generation, audio,
                media_type=media_type, guild_id=guild_id, request_id=str(uuid4()),
            )
        except GenerationConflict as exc:
            log.warning(
                "speech for guild %s dropped: %s — dropping the stale session",
                guild_id, exc,
            )
            self.drop(guild_id)
            return False
        except VoiceControllerError as exc:
            log.warning("speech for guild %s failed: %s", guild_id, exc)
            return False
        return True

    async def read_playback(self, guild_id: str) -> PlaybackReading:
        """Report missing sessions as unreachable because absence of a connection cannot
        establish idle playback.
        """
        session = self._sessions.get(guild_id)
        if session is None:
            return PlaybackReading.unreachable()
        return await session.read_playback()

    def expected_playback_id(self, guild_id: str) -> str | None:
        session = self._sessions.get(guild_id)
        return session.playback_id if session is not None else None

    def generation_for(self, guild_id: str) -> str | None:
        """Read the cached generation under the guild lock before teardown so delayed events
        cannot remove a replacement.
        """
        session = self._sessions.get(guild_id)
        return session.generation if session is not None else None

    def seen_event(self, event_id: str) -> bool:
        """Check deduplication without consuming the id because a failed transition must remain
        retryable.
        """
        return event_id in self._seen_event_id_set

    def last_event_seq(self, guild_id: str) -> int | None:
        """This GUILD's bookmark. A guild nora has consumed nothing for
        answers `None`, which reads as "no baseline yet" — never as a gap."""
        return self._last_event_seq.get(guild_id)

    def note_event_seq(self, guild_id: str, event_seq: int) -> None:
        """Advance the sequence watermark only after processing succeeds. Ignore older sequences
        so replay cannot move it backward.
        """
        last = self._last_event_seq.get(guild_id)
        if last is None or event_seq > last:
            self._last_event_seq[guild_id] = event_seq

    async def adopt_boot_voice_sessions(self, voice_guild_ids: Iterable[str]) -> None:
        """Adopt only existing connections. Config identifies guilds and only the controller
        knows the live channel. Without adoption a guild with no saved music session loses
        speech replies.
        """
        for guild_id in voice_guild_ids:
            if not guild_id:
                continue
            try:
                status = await self._client_for(guild_id).status(guild_id)
                if status.get("voice") != "connected":
                    continue
                channel_id = status.get("channel_id")
                if not isinstance(channel_id, str) or not channel_id:
                    log.warning(
                        "boot voice adoption for guild %s: controller reports "
                        "connected with no channel_id — nothing to adopt",
                        guild_id,
                    )
                    continue
                await self.join(guild_id, channel_id)
            except VoiceControllerNoConnection:
                # Treat a missing guild connection as ordinary cold startup because one
                # controller serves multiple guilds. INFO, not WARNING: a warning on every
                # boot is one people learn to scroll past.
                log.info(
                    "boot voice adoption for guild %s: the controller holds no "
                    "connection for it — nothing to adopt", guild_id,
                )
            except VoiceControllerError as exc:
                log.warning(
                    "boot voice adoption for guild %s failed: %s — will retry "
                    "on the next join/send", guild_id, exc,
                )

    def consume_event_id(self, event_id: str) -> bool:
        """Commit the callback id only after successful processing because early acknowledgement
        would suppress retries. True marks first consumption.
        """
        if event_id in self._seen_event_id_set:
            return False
        self._seen_event_ids.append(event_id)
        self._seen_event_id_set.add(event_id)
        while len(self._seen_event_ids) > self._event_id_bound:
            evicted = self._seen_event_ids.popleft()
            self._seen_event_id_set.discard(evicted)
        return True
