"""Look at what the controllers really play: a start and a refusal are read when they happen, and a
stall, a lost event or a controller that started anew afterwards tells nobody."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from nora.domain.playback_liveness import PlaybackReading, PlaybackVerdict, judge_playback
from nora.platform.discord.music_player import MusicPlayer, Started

log = logging.getLogger("nora.music")

#: What a guild's controller says it plays, unreachable when it cannot be asked.
ReadPlayback = Callable[[str], Awaitable[PlaybackReading]]
#: Whether anybody is in a voice channel, None while nobody can tell.
PeopleIn = Callable[[str], bool | None]

# Poll twice within the controller's 60 s start deadline so missing audio is detected within a
# minute.
_POLL_SECONDS = 30.0


class _Ended(Protocol):
    async def __call__(self, guild_id: str, *, started: Started | None = None) -> bool: ...


class _Failed(Protocol):
    async def __call__(
        self, guild_id: str, *, playback_id: str | None = None, reason: str | None = None,
        started: Started | None = None,
    ) -> bool: ...


class _Gone(Protocol):
    async def __call__(self, guild_id: str, *, generation: str | None = None) -> None: ...


@dataclass(frozen=True, slots=True)
class WatchActs:
    """What follows from a look. Each takes the guild's lock and checks again under it."""

    ended: _Ended
    failed: _Failed
    gone: _Gone
    elsewhere: Callable[[str], Awaitable[bool]]


class MusicWatch:
    """Holds what is believed of each player against its controller, and has the difference put
    right."""

    def __init__(
        self, players: Mapping[str, MusicPlayer], read_playback: ReadPlayback | None,
        metrics: Any | None, acts: WatchActs,
    ) -> None:
        self._players, self._read_playback = players, read_playback
        self._metrics, self._acts = metrics, acts
        self._people_in: PeopleIn = lambda _channel_id: None
        self._task: asyncio.Task[None] | None = None
        # The position DELTA is the measurement, so one sample never calls a track wedged.
        self._last_reading: dict[str, PlaybackReading] = {}

    def start(
        self, people_in: PeopleIn, *,
        spawn: Callable[[Coroutine[Any, Any, None]], asyncio.Task[None]],
        clock_sleep: Callable[[float], Awaitable[None]],
    ) -> None:
        """Look every 30 seconds. `people_in` says whether there is anybody to play for."""
        self._people_in = people_in
        if self._read_playback is None or self._task is not None:
            return
        self._task = spawn(self._loop(clock_sleep))

    async def _loop(self, clock_sleep: Callable[[float], Awaitable[None]]) -> None:
        while True:
            await clock_sleep(_POLL_SECONDS)
            try:
                await self.look()
            except Exception:
                log.exception("music liveness poll failed")

    async def look(self) -> dict[str, PlaybackVerdict]:
        """One pass over every guild with a player, and the verdict on each."""
        if self._read_playback is None:
            return {}
        return {guild_id: await self._look_at(guild_id, self._read_playback)
                for guild_id in list(self._players)}

    async def _look_at(self, guild_id: str, read_playback: ReadPlayback) -> PlaybackVerdict:
        player = None if await self._acts.elsewhere(guild_id) else self._players.get(guild_id)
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
        run = player.run
        current = await read_playback(guild_id)
        previous = self._last_reading.get(guild_id)
        verdict = judge_playback(
            previous=previous,
            current=current,
            believed_playing=True,
            believed_paused=bool(status.paused),
            started_on=started.since,
        )
        # UNKNOWN keeps the previous reading: a single unreachable poll must
        # not reset the delta and hand the next poll a free pass.
        if verdict is not PlaybackVerdict.UNKNOWN or not current.connected:
            self._last_reading[guild_id] = current
        self._record_liveness(guild_id, verdict)
        if (started.playback is None and current.playback_id is not None
                and current.since == started.since and player.started is started):
            player.learn_playback(current.playback_id)
        await self._act_on_verdict(guild_id, verdict, current, previous, player, started, run)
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
        run: str | None,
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
            await self._acts.ended(guild_id, started=started)
            return
        if verdict is PlaybackVerdict.GONE:
            await self._acts.gone(guild_id, generation=run)
            return
        if verdict is PlaybackVerdict.CUT and not self._people_in(player.voice_channel_id):
            # Nothing starts in an empty room. Somebody may come back before the controller
            # leaves it, so the next look asks again.
            log.info("music of guild %s was cut off and nobody is there to hear it", guild_id)
            return
        await self._acts.failed(
            guild_id,
            playback_id=current.playback_id,
            reason=f"liveness-{verdict.value}", started=started,
        )
