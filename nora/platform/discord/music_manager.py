"""Manage per-guild players, connection admission and distinct idle and empty-channel teardown.
End-music (stop, idle expiry) keeps the controller's voice connection; leave-voice (exit, an
emptied channel, voice death) also destroys it."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from datetime import datetime
from typing import Any
from uuid import uuid4

from nora.domain.music import (
    AUTOPLAY_PERSON_ID,
    MusicQueueStore,
    MusicSession,
    MusicSessionStore,
    QueuedTrack,
)
from nora.domain.playback_liveness import (
    PlaybackReading,
    PlaybackVerdict,
    judge_playback,
)
from nora.domain.ports import TrackSource
from nora.domain.prompt import one_line
from nora.infra.voice.http_controller import VoiceControllerRefused, VoiceControllerUncertain
from nora.platform.discord import music_messages as m
from nora.platform.discord.music_notify import notice_event
from nora.platform.discord.music_player import (
    MusicPlayer,
    PlayerStatus,
    PlayOutcome,
    Started,
    VoiceSession,
    _PendingPlay,
)

log = logging.getLogger("nora.music")

Connect = Callable[[], Awaitable[VoiceSession]]
Spawn = Callable[[Coroutine[Any, Any, None]], "asyncio.Task[None]"]
ClockSleep = Callable[[float], Awaitable[None]]
# Capture the starting channel when the session is created for later notifications.
Notify = Callable[[str], Awaitable[None]]
# Reads the playback id nora currently expects the controller to be playing
# for a guild (`VoiceControllerHub.expected_playback_id` in production) —
# the staleness probe `on_track_finished` applies UNDER the guild lock.
PlaybackProbe = Callable[[str], str | None]
# Read the live generation to detect stale lifecycle callbacks.
GenerationProbe = Callable[[str], str | None]
# Drop dead cached sessions without attempting another controller exit. Runs inside the guild lock.
DropVoiceSession = Callable[[str], None]
# Exits a guild's voice connection through the hub
# (`VoiceControllerHub.exit` in production) — the channel-emptied policy
# for a session that has NO music player (voice-only: leaving IS exiting).
ExitVoiceSession = Callable[[str], Awaitable[bool]]

#: Reads one guild's live playback state off the audio-controller. `None`
#: when no session is wired (tests, or a deployment with no voice).
ReadPlayback = Callable[[str], Awaitable[PlaybackReading]]
#: Whether anybody is in a voice channel, None while nobody can tell.
PeopleIn = Callable[[str], bool | None]

# Poll twice within the controller's 60 s start deadline so missing audio is detected within a
# minute.
_LIVENESS_POLL_SECONDS = 30.0

# Two retries cover an expired CDN address and a refreshed source session. Bound retries so a dead
# track cannot hold the guild in silence.
_MAX_STREAM_RETRIES = 2


class MusicPlayerManager:
    def __init__(
        self,
        *,
        queue_store: MusicQueueStore,
        session_store: MusicSessionStore,
        track_source: TrackSource,
        idle_timeout_seconds: float,
        spawn: Spawn,
        clock_sleep: ClockSleep = asyncio.sleep,
        autoplay_enabled: bool = False,
        autoplay_prewarm_seconds: float = 0.0,
        playback_probe: PlaybackProbe | None = None,
        read_playback: ReadPlayback | None = None,
        metrics: Any | None = None,
        generation_probe: GenerationProbe | None = None,
        drop_voice_session: DropVoiceSession | None = None,
        exit_voice_session: ExitVoiceSession | None = None,
    ) -> None:
        self._queue_store = queue_store
        self._session_store = session_store
        self._track_source = track_source
        self._idle_timeout_seconds = idle_timeout_seconds
        self._spawn = spawn
        self._clock_sleep = clock_sleep
        self._autoplay_enabled = autoplay_enabled
        self._autoplay_prewarm_seconds = autoplay_prewarm_seconds
        self._playback_probe = playback_probe
        self._read_playback = read_playback
        # Optional on purpose: every other collaborator here is injected the
        # same way, and a manager built without metrics must still run.
        self._metrics = metrics
        self._generation_probe = generation_probe
        self._drop_voice_session = drop_voice_session
        self._exit_voice_session = exit_voice_session
        self._players: dict[str, MusicPlayer] = {}
        self._idle_tasks: dict[str, asyncio.Task[None]] = {}
        # The previous liveness reading per guild — the position DELTA is the
        # measurement, so one sample is never enough to call a track wedged.
        self._last_reading: dict[str, PlaybackReading] = {}
        # Remember completed playback IDs because the outbox retries unanswered deliveries and a
        # duplicate must not advance twice.
        self._finish_consumed: dict[str, str] = {}
        self._liveness_task: asyncio.Task[None] | None = None
        self._people_in: PeopleIn = lambda _channel_id: None
        self._notify: dict[str, Notify] = {}
        # The stale-stream retry budget: guild -> (locator, attempts spent).
        # One entry per guild, replaced whenever a different track fails, so
        # it cannot grow past the number of live guilds.
        self._stream_retries: dict[str, tuple[str, int]] = {}
        # Serialize lookup, connection and enqueue across awaits so concurrent plays cannot race.
        self._guild_locks: dict[str, asyncio.Lock] = {}

    def has_session(self, guild_id: str) -> bool:
        return guild_id in self._players

    async def play(
        self,
        *,
        guild_id: str,
        query_or_url: str,
        requested_by: str,
        added_at: datetime,
        connect: Connect | None,
        notify: Notify | None = None,
        voice_channel_id: str | None = None,
        notify_channel_id: str | None = None,
    ) -> PlayOutcome | None:
        """Lock the entire decision through enqueue so concurrent plays cannot allocate the same
        queue position. Release for outbound playback so controls stay responsive. None means a new
        session lacked a connection."""
        lock = self._guild_locks.setdefault(guild_id, asyncio.Lock())
        async with lock:
            is_new_session = guild_id not in self._players
            player = await self._get_or_create(
                guild_id, connect, voice_channel_id, notify_channel_id,
            )
            if player is None:
                return None
            if is_new_session and notify is not None:
                self._notify[guild_id] = notify
            # Cancel before slow resolution so the idle timer cannot fire while enqueue is pending.
            self._cancel_idle_disconnect(guild_id)
            queued, pending, was_idle = await player.play_prepare(
                query_or_url=query_or_url, requested_by=requested_by, added_at=added_at,
            )
        _, uncertain = await self._commit_and_finish(guild_id, player, pending)
        if uncertain is not None:
            raise uncertain
        return player.play_outcome(queued=queued, was_idle=was_idle)

    async def skip(self, guild_id: str) -> QueuedTrack | None:
        # Use the same guild lock as play and completion to prevent concurrent advances during skip.
        lock = self._guild_locks.setdefault(guild_id, asyncio.Lock())
        async with lock:
            player = self._players.get(guild_id)
            if player is None:
                return None
            skipped, pending, stop_audio = await player.skip_prepare()
        if stop_audio:
            # Without a replacement, stop the skipped audio explicitly outside the lock. The
            # controller serializes racing requests in arrival order.
            await player.stop_audio()
        status, uncertain = await self._commit_and_finish(guild_id, player, pending)
        if uncertain is not None:
            raise uncertain
        # Skip's own reply already names what was skipped
        # (`music_commands.py`) -- this announces what's now playing next,
        # the same notification a natural track-end gets.
        await self._notify_now_playing(guild_id, status)
        return skipped

    @staticmethod
    def _holds(player: MusicPlayer | None, started: Started | None) -> bool:
        """Whether what the watch saw of a track is still so: it is the current one, unpaused."""
        return started is None or (
            player is not None and player.started is started and not player.paused)

    async def on_track_finished(
        self, guild_id: str, *, playback_id: str | None = None, started: Started | None = None,
    ) -> bool:
        """Check playback under the guild lock because a concurrent skip can invalidate a match made
        before locking and advance twice. Skip the check only when the probe is absent."""
        # Serialize natural endings with voice teardown so both cannot advance concurrently.
        lock = self._guild_locks.setdefault(guild_id, asyncio.Lock())
        async with lock:
            if (
                playback_id is not None
                and self._playback_probe is not None
                and playback_id != self._playback_probe(guild_id)
            ):
                log.info(
                    "track-finished for guild %s ignored: playback %s is not the "
                    "currently-expected one (a superseded track's tail)",
                    guild_id, playback_id,
                )
                return False
            if playback_id is not None and self._finish_consumed.get(guild_id) == playback_id:
                log.info(
                    "track-finished for guild %s ignored: playback %s already "
                    "drove an advance (a retried delivery)", guild_id, playback_id,
                )
                return False
            player = self._players.get(guild_id)
            if player is None or not self._holds(player, started):
                return False
            if started is not None:
                playback_id = started.playback
            if playback_id is not None:
                self._finish_consumed[guild_id] = playback_id
            # A track that ended on its own clears whatever retry budget it
            # spent, so a later failure on a DIFFERENT track starts fresh.
            self._stream_retries.pop(guild_id, None)
            try:
                pending = await player.prepare_advance()
            except BaseException:
                self._release_finish(guild_id, playback_id)
                raise
        try:
            status, uncertain = await self._commit_and_finish(guild_id, player, pending)
        except BaseException:
            # A transition that RAISES is left unconsumed so the outbox
            # retry gets a genuine second attempt; the consumed mark must not
            # turn that retry into a "duplicate" and leave the room silent.
            self._release_finish(guild_id, playback_id)
            raise
        # This is the ONE transition with no slash-command reply of its own
        # — a track ending naturally and the next one auto-starting is
        # otherwise silent in Discord.
        if uncertain is None:
            await self._notify_now_playing(guild_id, status)
        return True

    def _release_finish(self, guild_id: str, playback_id: str | None) -> None:
        if playback_id is not None and self._finish_consumed.get(guild_id) == playback_id:
            del self._finish_consumed[guild_id]

    def _take_stream_retry(self, guild_id: str, locator: str) -> bool:
        """Charge retries by locator because every retry creates a new playback ID."""
        recorded, spent = self._stream_retries.get(guild_id, (locator, 0))
        if recorded != locator:
            spent = 0  # a different track's failure — its own budget
        if spent >= _MAX_STREAM_RETRIES:
            self._stream_retries.pop(guild_id, None)
            return False
        self._stream_retries[guild_id] = (locator, spent + 1)
        return True

    async def on_stream_failed(
        self, guild_id: str, *, playback_id: str | None = None, reason: str | None = None,
        started: Started | None = None,
    ) -> bool:
        """Check playback under the guild lock so a superseded failure cannot advance twice. Refresh
        before advancing until the locator budget runs out. Avoid duplicate announcements during
        retries."""
        lock = self._guild_locks.setdefault(guild_id, asyncio.Lock())
        async with lock:
            if (
                playback_id is not None
                and self._playback_probe is not None
                and playback_id != self._playback_probe(guild_id)
            ):
                log.info(
                    "stream-failed for guild %s ignored: playback %s is not the "
                    "currently-expected one (a superseded track's tail)",
                    guild_id, playback_id,
                )
                return False
            player = self._players.get(guild_id)
            if player is None or not self._holds(player, started):
                return False
            if player.paused:
                # It is begun again when somebody resumes it, and never by itself.
                log.info("stream-failed for guild %s: its track is paused and stays so", guild_id)
                return False
            if self._metrics is not None:
                try:
                    self._metrics.inc(
                        "nora_music_stream_failed_total",
                        guild_id=guild_id, reason=reason or "unknown",
                    )
                except Exception:  # telemetry must never break playback
                    log.exception("music stream-failed metric failed for guild %s", guild_id)
            pending = None
            locator = player.now_playing_locator
            if locator is not None and self._take_stream_retry(guild_id, locator):
                _, spent = self._stream_retries[guild_id]
                log.warning(
                    "music stream failed for guild %s (playback %s): %s — "
                    "re-resolving the same track, attempt %d of %d",
                    guild_id, playback_id, reason, spent, _MAX_STREAM_RETRIES,
                )
                pending = await player.retry_current_prepare()
            retrying = pending is not None
            if not retrying:
                log.warning(
                    "music stream failed for guild %s (playback %s): %s — advancing",
                    guild_id, playback_id, reason,
                )
                self._stream_retries.pop(guild_id, None)
                pending = await player.prepare_advance()
        status, uncertain = await self._commit_and_finish(guild_id, player, pending)
        if not retrying and uncertain is None:
            await self._notify_now_playing(guild_id, status)
        return True

    async def _commit_and_finish(
        self, guild_id: str, player: MusicPlayer, pending: _PendingPlay | None,
    ) -> tuple[PlayerStatus, VoiceControllerUncertain | None]:
        """Unlock for HTTP so controls stay responsive. Relock to check for skips before saving."""
        # `uncertain` is why nobody knows whether the track plays, when that is so.
        committed = None if pending is None else await player.commit_pending(pending)
        uncertain = None if committed is None else committed.uncertain
        lock = self._guild_locks.setdefault(guild_id, asyncio.Lock())
        to_leave: MusicPlayer | None = None
        async with lock:
            if pending is not None and committed is not None:
                # Runs even when the player was popped mid-flight (a stop
                # landed while the POST was out): the zombie-audio guard
                # inside must still fire.
                await player.finish_pending(pending, committed)
            if self._players.get(guild_id) is player:
                status, to_leave = await self._after_transition(guild_id, player)
            else:
                # Torn down while the POST was in flight — nothing left to
                # schedule or evict.
                return await player.status(), uncertain
        if to_leave is not None:
            await to_leave.leave()
        return status, uncertain

    async def pause(self, guild_id: str) -> bool:
        # Serialize pause with stop so a late response cannot recreate a deleted session.
        lock = self._guild_locks.setdefault(guild_id, asyncio.Lock())
        async with lock:
            player = self._players.get(guild_id)
            return False if player is None else await player.pause()

    async def resume(self, guild_id: str) -> bool:
        # Same per-guild lock as `pause`.
        lock = self._guild_locks.setdefault(guild_id, asyncio.Lock())
        async with lock:
            player = self._players.get(guild_id)
            if player is None:
                return False
            try:
                return await player.resume()
            except VoiceControllerRefused as refused:
                if refused.reason != "nothing_playing":
                    raise
            pending = await player.begin_again()
        _, uncertain = await self._commit_and_finish(guild_id, player, pending)
        if uncertain is not None:
            raise uncertain
        return True

    async def top(self, guild_id: str, position: int) -> QueuedTrack | None:
        """Return None for both missing players and out-of-range positions."""
        lock = self._guild_locks.setdefault(guild_id, asyncio.Lock())
        async with lock:
            player = self._players.get(guild_id)
            return None if player is None else await player.top(position)

    async def set_volume(self, guild_id: str, volume: float) -> bool | None:
        """Distinguish an absent player (None) from rejected volume (False)."""
        # Same per-guild lock as `pause`: the volume response must not
        # persist over a concurrent stop's delete.
        lock = self._guild_locks.setdefault(guild_id, asyncio.Lock())
        async with lock:
            player = self._players.get(guild_id)
            return None if player is None else await player.set_volume(volume)

    async def status(self, guild_id: str) -> PlayerStatus | None:
        player = self._players.get(guild_id)
        return None if player is None else await player.status()

    async def stop(self, guild_id: str) -> None:
        """End music while leaving the voice connection available for wake replies."""
        # Serialize stop with completion and voice death so late advances cannot restore playback.
        lock = self._guild_locks.setdefault(guild_id, asyncio.Lock())
        async with lock:
            player = self._detach_for_end_music(guild_id)
        if player is not None:
            await player.stop()

    async def leave_voice(self, guild_id: str) -> None:
        """`/discord exit` — LEAVE-VOICE (end-music AND destroy the
        connection), with no announcement: the command replies itself."""
        # Same per-guild lock as `play()`/`stop()`; same lock-release reasoning
        # as `stop()` above — `player.leave()` is TWO controller
        # HTTP round-trips (`/music/stop` then `/voice/exit`).
        lock = self._guild_locks.setdefault(guild_id, asyncio.Lock())
        async with lock:
            player, _ = self._detach_for_leave(guild_id)
        if player is not None:
            await player.leave()

    async def on_voice_channel_emptied(
        self, guild_id: str, *,
        generation: str | None = None, channel_id: str | None = None,
    ) -> None:
        """Leave immediately when the last human leaves. Verify channel and generation under lock
        first so a delayed empty event cannot tear down a replacement session. A voice-only join
        with no player still leaves: the hub exits the connection directly."""
        lock = self._guild_locks.setdefault(guild_id, asyncio.Lock())
        exit_only: ExitVoiceSession | None = None
        leaving: MusicPlayer | None = None
        async with lock:
            if not self._generation_matches(guild_id, generation):
                log.info(
                    "channel-emptied for guild %s ignored: generation %r is not "
                    "the live one (a delayed event from before an exit/rejoin)",
                    guild_id, generation,
                )
                return
            player = self._players.get(guild_id)
            if (
                channel_id is not None and player is not None
                and player.voice_channel_id != channel_id
            ):
                log.info(
                    "channel-emptied for guild %s ignored: channel %r is not the "
                    "session's channel %r",
                    guild_id, channel_id, player.voice_channel_id,
                )
                return
            if player is None and self._exit_voice_session is not None:
                # Voice-only session: leaving IS exiting the connection.
                exit_only = self._exit_voice_session
            else:
                if self._drop_voice_session is not None:
                    # The player's `leave` below exits the connection
                    # itself; the hub just forgets the cached session so
                    # nothing reuses a dead generation.
                    self._drop_voice_session(guild_id)
                leaving, _ = self._detach_for_leave(guild_id)
        # The exit/leave HTTP call runs with the
        # lock released, same reason as `stop()`/`leave_voice()` above.
        if exit_only is not None:
            await exit_only(guild_id)
        elif leaving is not None:
            await leaving.leave()

    async def on_voice_death(self, guild_id: str, *, generation: str | None = None) -> None:
        """Handle voice loss even if the SDK reports connected. Check generation and drop the cached
        session under one guild lock so delayed events cannot remove a replacement. Announce the
        teardown, since no command reply covers it."""
        lock = self._guild_locks.setdefault(guild_id, asyncio.Lock())
        async with lock:
            if not self._generation_matches(guild_id, generation):
                log.info(
                    "voice-death for guild %s ignored: generation %r is not the "
                    "live one (a delayed event from before an exit/rejoin)",
                    guild_id, generation,
                )
                return
            if self._drop_voice_session is not None:
                # Drop the already-dead connection under the teardown lock so a delayed event cannot
                # remove a new session.
                self._drop_voice_session(guild_id)
            player, notify = self._detach_for_leave(guild_id)
        # `leave()` runs with the lock released,
        # same reason as `stop()`/`leave_voice()` above.
        if player is not None:
            await player.leave()
        await self._announce_teardown(guild_id, notify, player, generation=generation)

    def _generation_matches(self, guild_id: str, generation: str | None) -> bool:
        """Reject only proven generation mismatches because teardown is idempotent."""
        if generation is None or self._generation_probe is None:
            return True
        current = self._generation_probe(guild_id)
        if current is None:
            return True
        return generation == current

    async def persisted_sessions(self) -> Sequence[MusicSession]:
        """List prior sessions for the platform's boot-time eligibility check."""
        return await self._session_store.all()

    async def discard_persisted_session(self, guild_id: str) -> None:
        """Remove nonresumable rows without creating players for missing or empty channels. Clear
        the queue too, or its orphaned rows would jump ahead of a later unrelated play."""
        await self._queue_store.clear(guild_id)
        await self._session_store.delete(guild_id)

    async def resume_persisted_session(
        self, session: MusicSession, *, connect: Connect, notify: Notify,
    ) -> None:
        """Reconcile live playback under the guild lock before restoring persisted tracks. Adopt
        surviving playback without a new play call because replay would cut live audio."""
        lock = self._guild_locks.setdefault(session.guild_id, asyncio.Lock())
        async with lock:
            if session.guild_id in self._players:
                return  # already has a live player; do not clobber it
            voice = await connect()
            player = MusicPlayer(
                guild_id=session.guild_id, queue=self._queue_store, source=self._track_source,
                voice=voice, session=self._session_store,
                voice_channel_id=session.voice_channel_id,
                notify_channel_id=session.notify_channel_id,
                autoplay_enabled=self._autoplay_enabled,
                autoplay_prewarm_seconds=self._autoplay_prewarm_seconds,
                loop=asyncio.get_running_loop(),
            )
            self._players[session.guild_id] = player
            self._notify[session.guild_id] = notify
            live_playback = getattr(voice, "playback_id", None)
            # A paused track waits for whoever resumes it, whether the controller still has it.
            adopted_live = bool(live_playback) or (
                session.paused and session.now_playing_locator is not None)
            if adopted_live:
                log.info(
                    "boot resume for guild %s: the controller is already playing "
                    "(playback %s), or it was paused — adopting the persisted track without "
                    "replaying", session.guild_id, live_playback,
                )
                if (
                    session.now_playing_source is not None
                    and session.now_playing_locator is not None
                ):
                    player.adopt_persisted_now_playing(
                        source=session.now_playing_source,
                        locator=session.now_playing_locator,
                        title=session.now_playing_title or "",
                        paused=session.paused, volume=session.volume,
                    )
            else:
                resumed = False
                begun = getattr(voice, "since", None)
                # A connection older than the song, with no sound on it: the song has ended there.
                ended = begun is not None and begun <= session.updated_at
                if (
                    not ended and session.now_playing_source is not None
                    and session.now_playing_locator is not None
                ):
                    resumed = await player.resume_from_persisted(
                        source=session.now_playing_source, locator=session.now_playing_locator,
                        title=session.now_playing_title or "", volume=session.volume,
                    )
                if not resumed:
                    # Restore the last track before advancing so autoplay can restart on an empty
                    # queue.
                    if (
                        session.last_played_source is not None
                        and session.last_played_locator is not None
                    ):
                        player.seed_last_played(
                            source=session.last_played_source,
                            locator=session.last_played_locator,
                            title=session.last_played_title or "",
                        )
                    await player.on_track_finished()
            status, to_leave = await self._after_transition(session.guild_id, player)
        # Same lock-released `leave()` as
        # `_commit_and_finish` — see its docstring.
        if to_leave is not None:
            await to_leave.leave()
        if adopted_live:
            # The previous process already announced this track; adopting it
            # is not a transition, so announcing again would post it twice.
            return
        await self._notify_now_playing(session.guild_id, status)

    async def _get_or_create(
        self, guild_id: str, connect: Connect | None,
        voice_channel_id: str | None, notify_channel_id: str | None,
    ) -> MusicPlayer | None:
        """Require the caller's guild lock because asyncio locks cannot be reacquired."""
        existing = self._players.get(guild_id)
        if existing is not None:
            return existing
        if connect is None or voice_channel_id is None or notify_channel_id is None:
            return None
        voice = await connect()
        player = MusicPlayer(
            guild_id=guild_id, queue=self._queue_store, source=self._track_source, voice=voice,
            session=self._session_store, voice_channel_id=voice_channel_id,
            notify_channel_id=notify_channel_id, autoplay_enabled=self._autoplay_enabled,
            autoplay_prewarm_seconds=self._autoplay_prewarm_seconds,
            loop=asyncio.get_running_loop(),
        )
        self._players[guild_id] = player
        return player

    async def _after_transition(
        self, guild_id: str, player: MusicPlayer,
    ) -> tuple[PlayerStatus, MusicPlayer | None]:
        """Detach under lock and leave outside it because disconnect awaits HTTP."""
        status = await player.status()
        if getattr(player, "_session_dead", False):
            # Evict the dead player here because it cannot remove itself from the manager.
            player = self._detach_for_end_music(guild_id) or player
            return status, player
        if status.now_playing is None:
            self._schedule_idle_disconnect(guild_id)
        else:
            self._cancel_idle_disconnect(guild_id)
        return status, None

    async def _notify_now_playing(self, guild_id: str, status: PlayerStatus) -> None:
        now_playing = status.now_playing
        if now_playing is None:
            log.info(
                "notify_now_playing: nothing playing for guild %s — no notification",
                guild_id,
            )
            return
        notify = self._notify.get(guild_id)
        if notify is None:
            log.warning(
                "notify_now_playing: no notify closure registered for guild %s — "
                "auto-advance notification will NOT be sent (track: %s)",
                guild_id, one_line(now_playing.title),
            )
            return
        log.info(
            "notify_now_playing: sending notification for guild %s (track: %s)",
            guild_id, one_line(now_playing.title),
        )
        # The announcement identifies autoplay tracks that nobody requested.
        is_autoplay = now_playing.added_by_person_id == AUTOPLAY_PERSON_ID
        line = (
            m.autoplay_now_playing_line(now_playing)
            if is_autoplay
            else m.now_playing_line(now_playing)
        )
        with notice_event(str(now_playing.id)):
            await notify(line)

    def _schedule_idle_disconnect(self, guild_id: str) -> None:
        """Replace the idle timer when playback and the queue are both empty."""
        self._cancel_idle_disconnect(guild_id)
        self._idle_tasks[guild_id] = self._spawn(self._idle_disconnect_after_timeout(guild_id))

    def _cancel_idle_disconnect(self, guild_id: str) -> None:
        task = self._idle_tasks.pop(guild_id, None)
        if task is not None:
            task.cancel()

    # --- liveness ----------------------------------------------------------

    def start_liveness_watch(self, people_in: PeopleIn) -> None:
        """Poll controller progress because boot and conflict reads cannot detect a later playback
        stall. `people_in` says whether there is anybody to play for."""
        self._people_in = people_in
        if self._read_playback is None or self._liveness_task is not None:
            return
        self._liveness_task = self._spawn(self._liveness_loop())

    async def _liveness_loop(self) -> None:
        while True:
            await self._clock_sleep(_LIVENESS_POLL_SECONDS)
            try:
                await self.reconcile_liveness()
            except Exception:
                log.exception("music liveness poll failed")

    async def reconcile_liveness(self) -> dict[str, PlaybackVerdict]:
        """One pass over every guild nora believes is playing.

        Returns the verdict per guild so a caller (and a test) can read what
        happened without scraping logs."""
        if self._read_playback is None:
            return {}
        verdicts: dict[str, PlaybackVerdict] = {}
        for guild_id in list(self._players):
            verdicts[guild_id] = await self._reconcile_guild(guild_id)
        return verdicts

    async def _reconcile_guild(self, guild_id: str) -> PlaybackVerdict:
        read_playback = self._read_playback
        if read_playback is None:
            return PlaybackVerdict.OK
        player = self._players.get(guild_id)
        if player is None:
            self._last_reading.pop(guild_id, None)
            return PlaybackVerdict.OK
        status = await player.status()
        believed_playing = status.now_playing is not None
        if not believed_playing:
            # Nothing is claimed, so there is nothing to falsify — and the
            # delta must not carry across a gap in which no track was live.
            self._last_reading.pop(guild_id, None)
            if self._metrics is not None:
                # Drop the belief to 0 rather than leaving the last value
                # standing: a stale 1 here would keep the divergence alert
                # firing forever after a track legitimately ended.
                self._metrics.gauge("nora_music_expected_playing", 0.0, guild_id=guild_id)
                self._metrics.gauge("nora_music_controller_playing", 0.0, guild_id=guild_id)
            return PlaybackVerdict.OK

        started = player.started
        if started is None:
            return PlaybackVerdict.OK  # it is on its way, and nobody has claimed yet that it plays
        current = await read_playback(guild_id)
        previous = self._last_reading.get(guild_id)
        verdict = judge_playback(
            previous=previous,
            current=current,
            believed_playing=True,
            believed_paused=bool(status.paused),
            started_on=started.run,
        )
        # UNKNOWN keeps the previous reading: a single unreachable poll must
        # not reset the delta and hand the next poll a free pass.
        if verdict is not PlaybackVerdict.UNKNOWN or not current.connected:
            self._last_reading[guild_id] = current
        self._record_liveness(guild_id, verdict)
        if (started.playback is None and current.playback_id is not None
                and current.run == started.run and player.started is started):
            player.learn_playback(current.playback_id)
        await self._act_on_verdict(guild_id, verdict, current, previous, player, started)
        return verdict

    def _record_liveness(self, guild_id: str, verdict: PlaybackVerdict) -> None:
        """Publish both gauges. Unknown playback must not read as zero, which means stopped."""
        metrics = self._metrics
        if metrics is None:
            return
        try:
            metrics.inc("nora_music_liveness_total", guild_id=guild_id, verdict=verdict.value)
            metrics.gauge("nora_music_expected_playing", 1.0, guild_id=guild_id)
            if verdict is PlaybackVerdict.UNKNOWN:
                return
            playing = 1.0 if verdict in (PlaybackVerdict.OK, PlaybackVerdict.PAUSED) else 0.0
            metrics.gauge("nora_music_controller_playing", playing, guild_id=guild_id)
        except Exception:  # telemetry must never break playback
            log.exception("music liveness metrics failed for guild %s", guild_id)

    async def _act_on_verdict(
        self,
        guild_id: str,
        verdict: PlaybackVerdict,
        current: PlaybackReading,
        previous: PlaybackReading | None,
        player: MusicPlayer,
        started: Started,
    ) -> None:
        if verdict in (PlaybackVerdict.OK, PlaybackVerdict.PAUSED):
            return
        if verdict is PlaybackVerdict.UNKNOWN:
            # Loud but inert. "I could not check" is not evidence of silence,
            # and acting on it would tear down live audio over a blip.
            log.warning(
                "music liveness for guild %s: UNKNOWN — the controller could not be "
                "read (reachable=%s connected=%s status=%s); belief left untouched",
                guild_id, current.reachable, current.connected, current.status,
            )
            return
        log.warning(
            "music liveness for guild %s: %s — controller status=%s position_ms=%s "
            "(was %s) autopaused=%s subscribers=%s; treating it as a failed stream",
            guild_id, verdict.value.upper(), current.status, current.position_ms,
            previous.position_ms if previous is not None else None,
            current.autopaused, current.subscribers,
        )
        if verdict is PlaybackVerdict.ENDED:
            await self.on_track_finished(guild_id, started=started)
            return
        if verdict is PlaybackVerdict.GONE:
            await self.on_voice_death(guild_id, generation=started.run)
            return
        if verdict is PlaybackVerdict.CUT and not self._people_in(player.voice_channel_id):
            # Nothing starts in an empty room. Somebody may come back before the controller
            # leaves it, so the next look asks again.
            log.info("music of guild %s was cut off and nobody is there to hear it", guild_id)
            return
        await self.on_stream_failed(
            guild_id,
            playback_id=current.playback_id,
            reason=f"liveness-{verdict.value}", started=started,
        )

    async def _idle_disconnect_after_timeout(self, guild_id: str) -> None:
        await self._clock_sleep(self._idle_timeout_seconds)
        # Serialize idle detachment with playback transitions and perform slow cleanup outside the
        # lock.
        lock = self._guild_locks.setdefault(guild_id, asyncio.Lock())
        async with lock:
            # Idle expiry is END-MUSIC —
            # the session ends but the connection STAYS; the controller
            # keeps it, e.g. for the wake path.
            player = self._detach_for_end_music(guild_id)
        if player is not None:
            await player.stop()

    def _detach_for_end_music(self, guild_id: str) -> MusicPlayer | None:
        """Detach player and timer under the guild lock before awaiting stop."""
        self._cancel_idle_disconnect(guild_id)
        self._notify.pop(guild_id, None)
        return self._players.pop(guild_id, None)

    def _detach_for_leave(self, guild_id: str) -> tuple[MusicPlayer | None, Notify | None]:
        """Capture the notifier under lock for use after voice teardown."""
        self._cancel_idle_disconnect(guild_id)
        notify = self._notify.pop(guild_id, None)
        return self._players.pop(guild_id, None), notify

    async def _announce_teardown(
        self, guild_id: str, notify: Notify | None, player: MusicPlayer | None,
        *, generation: str | None = None,
    ) -> None:
        """Announce voice death once, after the player and notifier have been detached."""
        if notify is None or player is None:
            return
        try:
            with notice_event(generation or str(uuid4())):
                await notify(m.connection_lost_line())
        except Exception:
            log.warning(
                "could not announce music teardown for guild %s", guild_id, exc_info=True,
            )

    async def _end_music(self, guild_id: str) -> None:
        """Compose both stop phases only when the caller holds no guild lock."""
        player = self._detach_for_end_music(guild_id)
        if player is not None:
            await player.stop()

    async def _leave(self, guild_id: str, *, announce: bool = False) -> None:
        """Leave outside the guild lock even if the controller already lost the connection."""
        player, notify = self._detach_for_leave(guild_id)
        if player is not None:
            await player.leave()
        if announce:
            await self._announce_teardown(guild_id, notify, player)
