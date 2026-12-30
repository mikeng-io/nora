"""The work a group's music sets going: fetching the sound of what plays now and next, picking a
song like the current one when nobody added what comes next, and letting go of a sound nobody
needs. `once` claims one recorded piece, does it and records the result; a loop only calls it.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from nora.music.domain.model import (
    AHEAD,
    LONGEST_SECONDS,
    Held,
    Sound,
    StoredSong,
    Work,
    tracks,
)
from nora.music.domain.ports import Made, MusicStore, SongSource, SoundBlobs, SoundMaker
from nora.music.domain.rules import GroupMusic, Song

log = logging.getLogger("nora.music.fetching")

#: How long a claim holds: longer than fetching and measuring the longest song takes.
LEASE_SECONDS = 180.0
#: Bytes put this recently are kept, so a sound another list just fetched is not taken from it.
IDLE_SECONDS = 600.0
#: After this many failures, about a minute, the list no longer waits for a song alone.
MOST_ATTEMPTS = 6
#: How many songs after one that does not come are looked at for one that does.
LOOKED_AHEAD = 3
#: A song that did not come is not picked again for this long.
REST = timedelta(hours=1)
_RECENT = 50


def _backoff(attempts: int) -> float:
    """Quick for about a minute, then ever slower, to one attempt each five minutes."""
    if attempts <= MOST_ATTEMPTS:
        return min(15.0, float(3.0 * 2 ** max(0, attempts - 1)))
    return min(300.0, float(15.0 * 2 ** min(attempts - MOST_ATTEMPTS, 5)))


def _wanted(music: GroupMusic, work: Work) -> set[str]:
    if work.detail == AHEAD:
        return tracks(music)
    return {s.found.track for s in ((music.now.song,) if music.now else ()) + music.next[:1]}


class Fetching:
    """Does one piece of a group's music's recorded work at a time, for whichever process asks."""

    def __init__(
        self, *, store: MusicStore, maker: SoundMaker, source: SongSource,
        blobs: SoundBlobs | None, owner: str | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._store = store
        self._maker = maker
        self._source = source
        self._blobs = blobs
        self._owner = owner or f"music-{uuid4()}"
        self._sleep = sleep
        self._clock = clock

    async def once(self) -> bool:
        """Claims one piece of work that is due, does it and records the result; False when
        there was none."""
        work = await self._store.claim(self._owner, LEASE_SECONDS)
        if work is None:
            return False
        try:
            if work.kind == "sound":
                await self._sound(work)
            elif work.kind == "pick":
                await self._pick(work)
            else:
                await self._drop(work)
        except Exception as exc:  # noqa: BLE001 — tried again later; names no song
            log.error("music work failed: kind=%s error=%s", work.kind, type(exc).__name__)
            await self._store.later(work, _backoff(work.attempts))
        return True

    async def run(self, *, interval_seconds: float) -> None:
        """Does whatever work is due, then waits `interval_seconds` before looking again."""
        while True:
            try:
                busy = await self.once()
            except Exception as exc:  # noqa: BLE001 — the store is away; looked at again later
                log.error("music work could not be claimed: %s", type(exc).__name__)
                busy = False
            if not busy:
                await self._sleep(interval_seconds)

    async def _sound(self, work: Work) -> None:
        song = await self._store.song(work.subject)
        held = await self._store.held(work.unit or "")
        if (song is None or song.unplayable or held is None
                or song.id not in _wanted(held.music, work) or await self._store.sound(song.id)):
            await self._store.finish(work)
            return
        if self._blobs is None:
            await self._store.later(work, _backoff(work.attempts))
            return
        made = await self._maker.make(song.locator)
        if not isinstance(made, Made):
            if made.never or await self._others_come(work):
                await self._pass_over(work, song, never=made.never)
                return
            if work.attempts >= MOST_ATTEMPTS:
                await self._go_around(song, held.music)
            await self._store.later(work, _backoff(work.attempts))
            return
        key = await self._blobs.put(data=made.data)
        sound = Sound(key=key, sha256=hashlib.sha256(made.data).hexdigest(),
                      size=len(made.data), levels=made.levels, sounds_from=made.sounds_from,
                      sounds_to=made.sounds_to)
        await self._store.keep_sound(work, sound)

    async def _others_come(self, work: Work) -> bool:
        """Whether another song was made since this one first failed: the source is not away."""
        return (work.attempts >= MOST_ATTEMPTS and work.failing_since is not None
                and await self._store.made_since(work.failing_since))

    async def _go_around(self, song: StoredSong, music: GroupMusic) -> None:
        """Lets a song that is here sound before one that does not come, and asks for others."""
        entries: dict[str, str] = {}
        for entry in music.next:
            if entry.found.track != song.id:
                entries.setdefault(entry.found.track, entry.id)
        missing = []
        for track, entry_id in list(entries.items())[:LOOKED_AHEAD]:
            if await self._store.sound(track) is None:
                missing.append(track)
            elif music.now is not None and music.now.song.found.track == song.id:
                await self._stand_aside(song, entry_id)
                return
        await self._store.look_ahead(song.unit, missing)

    async def _stand_aside(self, song: StoredSong, ready: str) -> None:
        async with self._store.change(song.unit) as change:
            held = change.held
            if held.music.now is not None and held.music.now.song.found.track == song.id:
                music = held.music.stand_aside(ready, self._clock())
                await change.write(Held(music, held.playing, held.report), None)

    async def _pass_over(self, work: Work, song: StoredSong, *, never: bool) -> None:
        """Moves the list past a song that cannot be had, and marks one that never can."""
        async with self._store.change(song.unit) as change:
            await (change.unplayable if never else change.failed)(song.id)
            held = change.held
            music = held.music
            for entry in music.next:
                if entry.found.track == song.id:
                    music = music.remove(entry.id)
            if music.now is not None and music.now.song.found.track == song.id:
                paused = music.now.paused
                music = music.go_past(music.now.song.id, self._clock())
                # Nobody pressed anything, so what was paused does not begin to sound.
                music = music.pause(self._clock()) if paused else music
            await change.write(Held(music, held.playing, held.report), None, heard=False)
        await self._store.finish(work)

    async def _pick(self, work: Work) -> None:
        """A song like the current one, when nobody has added what comes next."""
        unit = work.unit or ""
        held = await self._store.held(unit)
        now = held.music.now if held else None
        seed = await self._store.song(now.song.found.track) if now else None
        if held is None or now is None or seed is None or not held.music.wants_more \
                or now.song.id != work.detail:
            await self._store.finish(work)
            return
        played = {*await self._store.lately_played(unit, _RECENT), seed.locator}
        like = [t for t in await self._source.like(seed.locator)
                if 0 < t.seconds <= LONGEST_SECONDS and t.locator not in played]
        picked_one = False
        async with self._store.change(unit) as change:
            music = change.held.music
            for track in like:
                if not (music.wants_more and music.now and music.now.song.id == work.detail):
                    break
                song = await change.remember(track)
                rests = song.failed_at is not None and self._clock() - song.failed_at < REST
                if not song.unplayable and not rests:
                    picked_one = True
                    picked = music.pick(Song(str(uuid4()), song.found(), None))
                    await change.write(Held(picked, change.held.playing, change.held.report),
                                       None)
                    break
        # Nothing yet: the source may have been away, and the song still plays for a while.
        await (self._store.finish(work) if picked_one
               else self._store.later(work, _backoff(work.attempts)))

    async def _drop(self, work: Work) -> None:
        if await self._store.key_in_use(work.subject):
            await self._store.finish(work)
            return
        if self._blobs is None:
            await self._store.later(work, IDLE_SECONDS)
            return
        if await self._blobs.delete(key=work.subject, idle_seconds=IDLE_SECONDS) == "kept":
            await self._store.later(work, IDLE_SECONDS)
            return
        await self._store.finish(work)
