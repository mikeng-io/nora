"""Persist queue and session changes before returning so a restart restores the track and settings.
Never save a mid-track position. Advance on actual completion or explicit skip because playback is
driven by controller events."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, Protocol
from uuid import uuid4

from nora.domain.music import (
    AUTOPLAY_PERSON_ID,
    MusicQueueStore,
    MusicSession,
    MusicSessionStore,
    QueuedTrack,
)
from nora.domain.ports import ResolvedTrack, TrackSource
from nora.domain.prompt import one_line
from nora.infra.voice.http_controller import VoiceControllerUncertain

log = logging.getLogger("nora.music")


class VoiceSession(Protocol):
    """Expose awaitable controller operations because playback crosses an HTTP boundary. `play`
    replaces whatever is audible. Speech has no verb here; it streams through the voice hub."""

    async def play(
        self, stream_url: str, *,
        duration_seconds: float | None = None, resumable: bool | None = None,
    ) -> None: ...
    # The playback now expected of the controller, None when there is none or nobody knows it.
    playback_id: str | None

    async def pause(self) -> None: ...
    async def resume(self) -> None: ...
    async def stop(self) -> None: ...
    async def set_volume(self, volume: float) -> None: ...
    async def disconnect(self) -> None: ...


@dataclass(frozen=True, slots=True)
class PlayOutcome:
    status: Literal["playing", "queued", "nothing_found"]
    # The FIRST track — what's now playing, or the first of what got queued.
    # `queued_count` is 1 for an ordinary play/search and >1 only when
    # `query_or_url` resolved to a playlist.
    track: QueuedTrack | None
    queued_count: int = 1


@dataclass(frozen=True, slots=True)
class PlayerStatus:
    now_playing: QueuedTrack | None
    paused: bool
    queue: Sequence[QueuedTrack]


@dataclass(frozen=True, slots=True)
class _PendingPlay:
    """Keep the prepared track while the outbound request runs outside the manager lock."""

    track: QueuedTrack
    stream_url: str
    duration_seconds: float | None
    schedule_prewarm: bool


@dataclass(frozen=True, slots=True)
class _Committed:
    """How a play request ended. `uncertain` is why nobody knows whether the track plays."""

    ok: bool
    teardown_count: int
    playback_id: str | None = None
    uncertain: VoiceControllerUncertain | None = None


@dataclass(frozen=True, slots=True, eq=False)
class Started:
    """The playback the current track was started as, and since when the connection was there that
    it was started on, each None when not known."""

    since: datetime | None
    playback: str | None


class MusicPlayer:
    def __init__(
        self, *, guild_id: str, queue: MusicQueueStore, source: TrackSource, voice: VoiceSession,
        session: MusicSessionStore, voice_channel_id: str, notify_channel_id: str,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        autoplay_enabled: bool = False,
        autoplay_prewarm_seconds: float = 0.0,
        loop: asyncio.AbstractEventLoop | None = None,
    ) -> None:
        self._guild_id = guild_id
        self._queue = queue
        self._source = source
        self._voice = voice
        self._session = session
        self._voice_channel_id = voice_channel_id
        self._notify_channel_id = notify_channel_id
        self._clock = clock
        self._autoplay_enabled = autoplay_enabled
        # `0` disables prewarm entirely: the next autoplay pick is decided
        # only after the current track ends.
        self._autoplay_prewarm_seconds = autoplay_prewarm_seconds
        self._loop = loop
        self._now_playing: QueuedTrack | None = None
        # What the controller was told of that track, None until it was asked to play it.
        self.started: Started | None = None
        # Retain the last started track as an autoplay seed even when current playback clears.
        self._last_played: QueuedTrack | None = None
        self._paused = False
        self._volume = 1.0
        # Deduplicate autoplay against tracks actually started this session. Restart with a fresh
        # window because only the queue and playing state persist.
        self._played_locators: set[str] = set()
        # Resolve the next pick during playback to shorten gaps. None means no pick is ready.
        # Discard late results after skip or stop because they belong to a superseded track.
        self._prewarmed: ResolvedTrack | None = None
        self._prewarm_done = False
        self._prewarm_task: asyncio.Task[None] | None = None
        self._prewarm_for_locator: str | None = None
        self._prewarm_timer: asyncio.TimerHandle | None = None
        # Cache the resolved stream with its locator to avoid another network call at track end.
        self._prewarm_streams: dict[str, ResolvedTrack] = {}
        # Signal teardown to the manager because the player cannot remove itself from its registry.
        self._session_dead = False
        # Serialize play requests separately because the manager releases the guild lock during
        # HTTP.
        self._commit_lock = asyncio.Lock()
        # Detect stop by counter because volume can change without a current track, leaving track
        # identity unchanged across teardown.
        self._teardown_count = 0

    async def _persist_session(self) -> None:
        now_playing = self._now_playing
        last_played = self._last_played
        await self._session.upsert(MusicSession(
            guild_id=self._guild_id, voice_channel_id=self.voice_channel_id,
            notify_channel_id=self._notify_channel_id,
            now_playing_source=now_playing.source if now_playing else None,
            now_playing_locator=now_playing.url if now_playing else None,
            now_playing_title=now_playing.title if now_playing else None,
            paused=self._paused, volume=self._volume, updated_at=self._clock(),
            last_played_source=last_played.source if last_played else None,
            last_played_locator=last_played.url if last_played else None,
            last_played_title=last_played.title if last_played else None,
        ))

    async def play(
        self, *, query_or_url: str, requested_by: str, added_at: datetime,
    ) -> PlayOutcome:
        """Enqueue all playlist entries in order before deciding whether to start playback."""
        queued, pending, was_idle = await self.play_prepare(
            query_or_url=query_or_url, requested_by=requested_by, added_at=added_at,
        )
        if pending is not None:
            await self.finish_pending(pending, await self.commit_pending(pending))
        return self.play_outcome(queued=queued, was_idle=was_idle)

    async def play_prepare(
        self, *, query_or_url: str, requested_by: str, added_at: datetime,
    ) -> tuple[list[QueuedTrack], _PendingPlay | None, bool]:
        """Resolve and enqueue under the lock. Defer network playback to commit. A pending play of
        None means nothing needs to start."""
        resolved = await self._source.resolve(query_or_url=query_or_url)
        if not resolved:
            return [], None, self._now_playing is None
        # Await enqueues in sequence because concurrent position assignment can reorder a playlist.
        queued = [
            await self._queue.enqueue(
                guild_id=self._guild_id, source=track.source, url=track.locator,
                title=track.title, added_by_person_id=requested_by, added_at=added_at,
            )
            for track in resolved
        ]
        was_idle = self._now_playing is None
        pending = await self._advance_prepare() if was_idle else None
        return queued, pending, was_idle

    def play_outcome(
        self, *, queued: Sequence[QueuedTrack], was_idle: bool,
    ) -> PlayOutcome:
        """Report after finalization because a failed commit can tear down the session. Use actual
        playback because persisted tracks can precede the first new item."""
        if not queued:
            return PlayOutcome(status="nothing_found", track=None)
        if was_idle:
            return PlayOutcome(status="playing", track=self._now_playing, queued_count=len(queued))
        return PlayOutcome(status="queued", track=queued[0], queued_count=len(queued))

    async def skip(self) -> QueuedTrack | None:
        """Return the skipped track or None. Replacement playback supersedes existing audio, so stop
        explicitly only when the queue runs out."""
        skipped, pending, stop_audio = await self.skip_prepare()
        if pending is not None:
            await self.finish_pending(pending, await self.commit_pending(pending))
        elif stop_audio:
            await self._voice.stop()
        return skipped

    async def skip_prepare(self) -> tuple[QueuedTrack | None, _PendingPlay | None, bool]:
        """Decide under lock whether skip needs an explicit stop because no next track will replace
        the audio."""
        skipped = self._now_playing
        pending = await self._advance_prepare()
        stop_audio = pending is None and self._now_playing is None
        return skipped, pending, stop_audio

    async def stop_audio(self) -> None:
        """Just the controller stop — NO queue/session mutation. The
        manager's skip path calls it with the guild lock released
        when a skip leaves nothing to supersede the skipped track's audio."""
        await self._voice.stop()

    async def on_track_finished(self) -> None:
        """Advance without stopping because the controller already ended playback."""
        pending = await self._advance_prepare()
        if pending is None:
            return
        await self.finish_pending(pending, await self.commit_pending(pending))

    async def prepare_advance(self) -> _PendingPlay | None:
        """`on_track_finished`'s prepare phase, public for the manager's
        lock scoping (staleness check and decision under the guild lock, the
        POST outside it)."""
        return await self._advance_prepare()

    @property
    def now_playing_locator(self) -> str | None:
        """Key the retry budget by locator because each new stream has its own playback ID."""
        track = self._now_playing
        return None if track is None else track.url

    async def retry_current_prepare(self) -> _PendingPlay | None:
        """Refresh the current stream address or return None when nothing is playing. Refresh the
        source session first, bypass the prewarm cache, and leave the queue, prewarm and played
        history alone: the track continues, it did not finish."""
        track = self._now_playing
        if track is None:
            return None
        await self._source.refresh_session()
        resolved = await self._source.resolve(query_or_url=track.url)
        if not resolved:
            log.warning(
                "stale-stream retry for guild %s: %s (%s) no longer resolves — advancing",
                self._guild_id, one_line(track.title), one_line(track.url),
            )
            return None
        return _PendingPlay(
            track=track,
            stream_url=resolved[0].stream_url,
            duration_seconds=resolved[0].duration_seconds,
            schedule_prewarm=False,
        )

    async def begin_again(self) -> _PendingPlay | None:
        """Go on with a paused track the controller has lost, from its start and for the one who
        asked. The next one takes its place when it no longer resolves."""
        pending = await self.retry_current_prepare()
        self._paused = False
        return pending or await self._advance_prepare()

    async def pause(self) -> bool:
        if self._now_playing is None or self._paused:
            return False
        track = self._now_playing
        await self._voice.pause()
        if self._now_playing is not track:
            # Ignore pause responses that outlive their track because teardown may already have
            # completed.
            return False
        self._paused = True
        await self._persist_session()
        return True

    async def resume(self) -> bool:
        if self._now_playing is None or not self._paused:
            return False
        track = self._now_playing
        await self._voice.resume()
        if self._now_playing is not track:
            # Same as `pause`: the response landed after a teardown.
            return False
        self._paused = False
        await self._persist_session()
        return True

    async def set_volume(self, volume: float) -> bool:
        """Accept linear multipliers from silence at 0 through unchanged at 1 to double at 2.
        Refuse, never clamp, out-of-range values. Nothing needs to be playing for it to apply."""
        if not 0.0 <= volume <= 2.0:
            return False
        teardown_count = self._teardown_count
        await self._voice.set_volume(volume)
        if self._teardown_count != teardown_count:
            # Skip persistence after concurrent teardown to avoid recreating the deleted session.
            return False
        self._volume = volume
        await self._persist_session()
        return True

    async def resume_from_persisted(
        self, *, source: str, locator: str, title: str, volume: float,
    ) -> bool:
        """Restart from zero because mid-frame recovery is unsupported. Return False for a stale
        track so the caller resumes the actual queue."""
        self._volume = volume
        await self._voice.set_volume(volume)
        resolved = await self._source.resolve(query_or_url=locator)
        if not resolved:
            return False
        # The persisted track already left the queue. Keep unknown attribution and position at their
        # sentinel values.
        self._now_playing = QueuedTrack(
            id=uuid4(), guild_id=self._guild_id, position=-1, source=source,
            url=resolved[0].locator, title=title or resolved[0].title,
            added_by_person_id="", added_at=self._clock(),
        )
        # Same played-history record as `_advance`: a track resumed at
        # boot HAS played in this session and must occupy a dedup slot,
        # or the first autoplay pick after a restart could repeat it.
        self._played_locators.add(self._now_playing.url)
        # Restore the autoplay seed with the deduplication entry because the resumed track is now
        # the latest played.
        self._last_played = self._now_playing
        self._paused = False
        try:
            await self._voice.play(
                resolved[0].stream_url, duration_seconds=resolved[0].duration_seconds,
                # Same seekable-vs-live forwarding as `commit_pending`.
                resumable=resolved[0].duration_seconds is not None,
            )
        except Exception:
            # Apply ordinary dead-connection teardown on resume so failed reconnects cannot strand
            # sessions.
            log.exception(
                "voice connection dead for guild %s during persisted-session resume; "
                "tearing down",
                self._guild_id,
            )
            self._now_playing = None
            self._session_dead = True
            return False
        self._note_started(getattr(self._voice, "playback_id", None))
        await self._persist_session()
        return True

    @property
    def paused(self) -> bool:
        return self._paused

    @property
    def voice_channel_id(self) -> str:
        """The room its connection is in, as somebody may have moved her."""
        return getattr(self._voice, "room", None) or self._voice_channel_id

    @property
    def run(self) -> str | None:
        return getattr(self._voice, "run", None)

    def seed_last_played(self, *, source: str, locator: str, title: str) -> None:
        """Restore the autoplay seed at boot without playing it. Leave it eligible for a fresh pick
        because deduplication covers only tracks played this session."""
        self._last_played = QueuedTrack(
            id=uuid4(), guild_id=self._guild_id, position=-1, source=source,
            url=locator, title=title, added_by_person_id="", added_at=self._clock(),
        )

    def adopt_persisted_now_playing(
        self, *, source: str, locator: str, title: str, paused: bool, volume: float,
    ) -> None:
        """Take the persisted track as the current one without playing it: the controller still
        has it, or it was paused and waits to be resumed."""
        self._now_playing = QueuedTrack(
            id=uuid4(), guild_id=self._guild_id, position=-1, source=source,
            url=locator, title=title, added_by_person_id="", added_at=self._clock(),
        )
        self._played_locators.add(locator)
        self._last_played = self._now_playing
        self._paused, self._volume = paused, volume
        self._note_started(getattr(self._voice, "playback_id", None))

    def _note_started(self, playback_id: str | None) -> None:
        self.started = Started(getattr(self._voice, "since", None), playback_id)

    def learn_playback(self, playback_id: str) -> None:
        """The controller tells the playback whose start had no known end, so its end will count."""
        self._voice.playback_id = playback_id
        self._note_started(playback_id)

    async def stop(self) -> None:
        """Stop music without leaving voice so the wake path survives. Delete the persisted session
        in finally because a controller outage must not resurrect it on reboot."""
        self._cancel_prewarm()
        await self._queue.clear(self._guild_id)
        self._now_playing = None
        # Clear the seed on stop because later play starts a fresh session.
        self._last_played = None
        self._paused = False
        self._teardown_count += 1
        try:
            await self._voice.stop()
        finally:
            await self._session.delete(self._guild_id)

    async def leave(self) -> None:
        """End music and release voice even when the controller connection has already gone."""
        await self.stop()
        await self._voice.disconnect()

    async def top(self, position: int) -> QueuedTrack | None:
        """Move the selected track to the front by one-based display position. Return None for an
        invalid position, including an empty queue."""
        return await self._queue.move_to_front(self._guild_id, position=position)

    async def status(self) -> PlayerStatus:
        queue = await self._queue.queue_for(self._guild_id)
        return PlayerStatus(now_playing=self._now_playing, paused=self._paused, queue=queue)

    async def _advance(self) -> None:
        """Combine advance phases only for callers without a guild lock."""
        pending = await self._advance_prepare()
        if pending is None:
            return
        await self.finish_pending(pending, await self.commit_pending(pending))

    async def _advance_prepare(self) -> _PendingPlay | None:
        """Decide under the guild lock and defer the play request until release."""
        while True:
            # Save the autoplay seed before pop_next overwrites it. Fall back to the last played
            # track, or None when nothing has played yet.
            previous = self._now_playing or self._last_played
            # Skip queue reads when autoplay cannot prewarm.
            lookahead = self._autoplay_enabled and self._autoplay_prewarm_seconds > 0
            upcoming_count = None
            if lookahead:
                upcoming_count = len(await self._queue.queue_for(self._guild_id))
            self._now_playing = await self._queue.pop_next(self._guild_id)
            self._paused, self.started = False, None
            if self._now_playing is None:
                # Without this line, a queue that empties and stays empty has
                # nothing distinguishing WHY: disabled, no seed, or a pick
                # attempt that came back empty.
                log.info(
                    "autoplay check for guild %s: enabled=%s has_seed=%s",
                    self._guild_id, self._autoplay_enabled, previous is not None,
                )
                if (
                    self._autoplay_enabled and previous is not None
                    and await self._enqueue_autoplay_pick(previous)
                ):
                    continue  # `pop_next` above picks it right back up
                await self._persist_session()
                return None
            resolved: Sequence[ResolvedTrack]
            cached = self._prewarm_streams.pop(self._now_playing.url, None)
            if cached is not None:
                resolved = (cached,)
            else:
                resolved = await self._source.resolve(query_or_url=self._now_playing.url)
            if resolved:
                # Record only resolved tracks immediately before playback so failures consume no
                # deduplication slots.
                self._played_locators.add(self._now_playing.url)
                # Update the latest seed with the dedup entry so both describe the same started
                # track.
                self._last_played = self._now_playing
                return _PendingPlay(
                    track=self._now_playing,
                    stream_url=resolved[0].stream_url,
                    duration_seconds=resolved[0].duration_seconds,
                    # Prewarm only when this track is the LAST one in the
                    # queue: if more remain, autoplay will never fire at
                    # its end and the network calls would be pure waste.
                    schedule_prewarm=bool(
                        lookahead and upcoming_count is not None and upcoming_count <= 1
                    ),
                )
            log.warning(
                "queued track no longer resolves, skipping: %s (%s)",
                one_line(self._now_playing.title), one_line(self._now_playing.url),
            )

    async def commit_pending(self, pending: _PendingPlay) -> _Committed:
        """Send outside the guild lock because controller HTTP can stall. Serialize per player so
        the last request wins in decision order. Defer teardown of a dead connection until back
        under the guild lock."""
        teardown_count = self._teardown_count
        async with self._commit_lock:
            try:
                await self._voice.play(
                    pending.stream_url, duration_seconds=pending.duration_seconds,
                    # Missing duration marks a live source that cannot seek after speech
                    # interruption and would restart from zero.
                    resumable=pending.duration_seconds is not None,
                )
            except VoiceControllerUncertain as exc:
                log.warning("nobody knows whether guild %s hears its track; its queue is kept",
                            self._guild_id)
                return _Committed(True, teardown_count, uncertain=exc)
            except Exception:
                # A dead voice connection needs a fresh connection before playback can resume.
                log.exception(
                    "voice connection dead for guild %s; tearing down the session",
                    self._guild_id,
                )
                return _Committed(False, teardown_count)
        return _Committed(True, teardown_count, getattr(self._voice, "playback_id", None))

    async def finish_pending(self, pending: _PendingPlay, committed: _Committed) -> None:
        """Recheck under lock after HTTP because skip or stop can supersede the pending track. Stop
        orphaned audio only when no newer play supersedes it."""
        playback_id = committed.playback_id
        if not committed.ok:
            # An explicit stop or leave already cleaned up while the play was in flight; the guild's
            # rows may now belong to a newer session, so skip rather than clear them.
            if self._teardown_count != committed.teardown_count:
                log.info(
                    "guild %s: a stale play failure landed after an explicit "
                    "stop/leave already ran — skipping its redundant (and "
                    "possibly guild-row-destroying) cleanup",
                    self._guild_id,
                )
                return
            self._cancel_prewarm()
            self._now_playing = None
            try:
                await self._queue.clear(self._guild_id)
            except Exception:
                log.warning("could not clear queue after dead voice", exc_info=True)
            try:
                await self._voice.disconnect()
            except Exception:
                log.warning("voice disconnect after dead voice failed", exc_info=True)
            try:
                await self._session.delete(self._guild_id)
            except Exception:
                # Database cleanup must not prevent the dead flag because the manager relies on it
                # for eviction.
                log.warning("session delete after dead voice failed", exc_info=True)
            # Mark dead immediately so new plays cannot reuse the failed session and the monitor
            # cannot tear it down twice.
            self._session_dead = True
            return
        if self._session_dead or self._now_playing is not pending.track:
            # A stop keeps the voice session, which a new player may already drive, so stop only
            # while this play is still the connection's current playback.
            current_playback_id = getattr(self._voice, "playback_id", None)
            if self._now_playing is None and (
                playback_id is None or current_playback_id == playback_id
            ):
                try:
                    await self._voice.stop()
                except Exception:
                    log.warning(
                        "could not kill superseded playback for guild %s",
                        self._guild_id, exc_info=True,
                    )
            return
        self._note_started(playback_id)
        await self._persist_session()
        if pending.schedule_prewarm:
            self._schedule_prewarm(pending.duration_seconds)

    def _schedule_prewarm(self, duration_seconds: float | None) -> None:
        """Start prewarming the next autoplay choice before the expected track end."""
        now = self._now_playing
        if now is None or not duration_seconds or self._loop is None:
            return
        delay = duration_seconds - self._autoplay_prewarm_seconds
        if delay <= 0:
            return
        # Cancel first: the previous track's timer would otherwise spawn a second pick for this one.
        self._cancel_prewarm()
        # A stale pick from the previous track must not be consumed as if
        # it belonged to this one (a `related()` answer for the OLD seed
        # would seed the next autoplay from the wrong track).
        self._prewarmed = None
        self._prewarm_done = False
        self._prewarm_for_locator = now.url
        self._prewarm_timer = self._loop.call_later(delay, self._start_prewarm)

    def _start_prewarm(self) -> None:
        self._prewarm_timer = None
        now = self._now_playing
        if now is None or now.url != self._prewarm_for_locator:
            return  # the track it was scheduled for ended/skipped meanwhile
        self._prewarm_task = self._loop.create_task(self._prewarm_pick(now))  # type: ignore[union-attr]

    def _cancel_prewarm(self) -> None:
        task = self._prewarm_task
        self._prewarm_task = None
        self._prewarmed = None
        self._prewarm_done = False
        self._prewarm_streams.clear()
        if self._prewarm_timer is not None:
            self._prewarm_timer.cancel()
            self._prewarm_timer = None
        if task is not None:
            task.cancel()

    async def _prewarm_pick(self, previous: QueuedTrack) -> None:
        """Resolve the recommendation and its stream early to avoid track-end network work."""
        try:
            pick = await self._autoplay_pick(previous)
        except Exception:
            log.warning("autoplay prewarm failed", exc_info=True)
            return
        if self._prewarm_task is not asyncio.current_task():
            log.info("autoplay prewarm for %s superseded by a newer prewarm", previous.url)
            return  # a newer prewarm replaced this one; its result is stale
        if self._now_playing is None or self._now_playing.url != self._prewarm_for_locator:
            # Discard late results so a prewarm cannot overwrite the next track's choice.
            log.info(
                "autoplay prewarm for %s discarded as stale (now_playing=%s, pick=%s)",
                previous.url, self._now_playing.url if self._now_playing else None,
                pick.locator if pick is not None else None,
            )
            return  # the track it was scheduled for ended/skipped meanwhile
        self._prewarmed = pick
        self._prewarm_done = True
        if pick is not None:
            # Resolve the STREAM now, not at track-end. A stale stream URL
            # by play time is `_advance`'s ordinary unresolvable-track
            # outcome, never a crash.
            try:
                resolved = await self._source.resolve(query_or_url=pick.locator)
            except Exception:
                log.warning("autoplay prewarm stream resolve failed", exc_info=True)
                resolved = ()
            if resolved and self._prewarm_task is asyncio.current_task():
                self._prewarm_streams[pick.locator] = resolved[0]
            elif self._prewarm_task is asyncio.current_task():
                # Allow normal resolution during advance if prewarming found no playable stream.
                self._prewarmed = None
                self._prewarm_done = False

    async def _autoplay_pick(self, previous: QueuedTrack) -> ResolvedTrack | None:
        """Use a ready pick first. Empty or all-repeat mixes return None without retries."""
        prewarmed = self._prewarmed
        if self._prewarm_done and prewarmed is None:
            # An early empty result may be transient. Retry once at actual track end, then end the
            # chain if still empty.
            self._prewarm_done = False
        if prewarmed is not None:
            self._prewarmed = None
            self._prewarm_done = False
            if prewarmed.locator not in self._played_locators:
                log.info("autoplay pick: consumed prewarmed %s", prewarmed.locator)
                return prewarmed
            # The prewarmed pick was played in the meantime (a skip, a
            # user re-queue) -- fall through to a fresh pick below.
            log.info(
                "autoplay pick: prewarmed %s already played this session, falling "
                "through to a fresh related() call", prewarmed.locator,
            )
        # Timed: a slow or contended `related()` call
        # here is otherwise invisible -- the caller only ever sees the final
        # pick or `None`, never how long the live yt-dlp extraction took.
        started = self._clock()
        related = await self._source.related(locator=previous.url)
        elapsed = (self._clock() - started).total_seconds()
        if not related:
            log.info(
                "autoplay pick: related() for %s returned EMPTY after %.1fs",
                previous.url, elapsed,
            )
            return None
        pick = next(
            (t for t in related if t.locator not in self._played_locators),
            None,
        )
        if pick is None:
            log.info(
                "autoplay pick: related() for %s returned %d candidate(s) after "
                "%.1fs, but ALL already played this session",
                previous.url, len(related), elapsed,
            )
        else:
            log.info(
                "autoplay pick: related() for %s returned %d candidate(s) after "
                "%.1fs, picked %s",
                previous.url, len(related), elapsed, pick.locator,
            )
        return pick

    async def _enqueue_autoplay_pick(self, previous: QueuedTrack) -> bool:
        """Return True only when a recommendation actually entered the queue."""
        pick = await self._autoplay_pick(previous)
        if pick is None:
            return False
        await self._queue.enqueue(
            guild_id=self._guild_id, source=pick.source, url=pick.locator, title=pick.title,
            added_by_person_id=AUTOPLAY_PERSON_ID, added_at=self._clock(),
        )
        return True
