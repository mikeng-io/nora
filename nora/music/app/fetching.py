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

from nora.music.domain.model import LONGEST_SECONDS, Held, Sound, StoredSong, Work
from nora.music.domain.ports import Made, MusicStore, SongSource, SoundBlobs, SoundMaker
from nora.music.domain.rules import GroupMusic, Song

log = logging.getLogger("nora.music.fetching")

#: How long a claim holds: longer than fetching and measuring the longest song takes.
LEASE_SECONDS = 180.0
#: Bytes put this recently are kept, so a sound another list just fetched is not taken from it.
IDLE_SECONDS = 600.0
#: After this many failures, about a minute, a song may give way (`_gives_way`).
MOST_ATTEMPTS = 6
#: A song that did not come is not picked again for this long.
REST = timedelta(hours=1)
_RECENT = 50


def _backoff(attempts: int) -> float:
    """Quick for about a minute, then ever slower, to one attempt each five minutes."""
    if attempts <= MOST_ATTEMPTS:
        return min(15.0, 3.0 * 2 ** max(0, attempts - 1))
    return min(300.0, 15.0 * 2 ** min(attempts - MOST_ATTEMPTS, 5))


def _wanted(music: GroupMusic) -> set[str]:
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
                or song.id not in _wanted(held.music) or await self._store.sound(song.id)):
            await self._store.finish(work)
            return
        if self._blobs is None:
            await self._store.later(work, _backoff(work.attempts))
            return
        made = await self._maker.make(song.locator)
        if not isinstance(made, Made):
            if made.never or await self._gives_way(work, held.music):
                await self._pass_over(work, song, never=made.never)
            else:
                await self._store.later(work, _backoff(work.attempts))
            return
        key = await self._blobs.put(data=made.data)
        sound = Sound(key=key, sha256=hashlib.sha256(made.data).hexdigest(),
                      size=len(made.data), levels=made.levels, sounds_from=made.sounds_from,
                      sounds_to=made.sounds_to)
        await self._store.keep_sound(work, sound)

    async def _gives_way(self, work: Work, music: GroupMusic) -> bool:
        """Whether the list goes on without a song that does not come: the source has given another
        since it first failed, or it holds up a next song that is already here."""
        if work.attempts < MOST_ATTEMPTS:
            return False
        if work.failing_since is not None and await self._store.made_since(work.failing_since):
            return True
        holds_up = music.now is not None and music.now.song.found.track == work.subject
        following = next((s for s in music.next if s.found.track != work.subject), None)
        return (holds_up and following is not None
                and await self._store.sound(following.found.track) is not None)

    async def _pass_over(self, work: Work, song: StoredSong, *, never: bool) -> None:
        """Moves the list past a song that cannot be had, and marks one that never can."""
        async with self._store.change(song.unit) as change:
            await (change.unplayable if never else change.failed)(song.id)
            held = change.held
            music = held.music
            if music.now is not None and music.now.song.found.track == song.id:
                music = music.go_past(music.now.song.id, self._clock())
            for entry in music.next:
                if entry.found.track == song.id:
                    music = music.remove(entry.id)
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
