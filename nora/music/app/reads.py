"""Reads of a group's music for a person: the list, the songs played, finding one, one song with
its loudness, the sound of a song on their list, and a song's picture. Each asks whether the
person is in the unit; to anyone else there is no such list, song, sound or picture. No read
fetches a sound.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TypeVar

from nora.domain.api import (
    InvalidCursorError,
    Page,
    Read,
    ReadOutcome,
    Scope,
    ScopeKind,
    decode_cursor,
    encode_cursor,
)
from nora.music.domain.model import FOUND_MAX, LONGEST_SECONDS, Held, Sound, StoredSong
from nora.music.domain.ports import MemberUnits, MusicStore, PersonNames, SongSource, SoundBlobs
from nora.music.domain.rules import GroupMusic

log = logging.getLogger("nora.music.reads")

T = TypeVar("T")
_SCOPE = Scope(kind=ScopeKind.SELF)
_SOURCE = "music"
_HISTORY_ORDER = "played_at_desc"
_FOUND_ORDER = "source"


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class ListView:
    """A unit's list at `now`, with the names of the people it names."""

    unit: str
    held: Held
    names: dict[str, str]
    now: datetime


@dataclass(frozen=True, slots=True)
class SongView:
    """A song with the name of who last added it, and its loudness when it was asked for."""

    song: StoredSong
    names: dict[str, str]
    sound: Sound | None = None


@dataclass(frozen=True, slots=True)
class SongBytes:
    """A song's sound or picture, with its hash."""

    data: bytes
    sha256: str


class MusicReads:
    """Answers a person's reads of their units' music."""

    def __init__(
        self, *, store: MusicStore, member_units: MemberUnits, names: PersonNames,
        source: SongSource | None = None, blobs: SoundBlobs | None = None,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        self._store = store
        self._member_units = member_units
        self._names = names
        self._source = source
        self._blobs = blobs
        self._clock = clock

    def _read(self, payload: T | None, *, outcome: ReadOutcome | None = None) -> Read[T]:
        found = ReadOutcome.OK if payload is not None else ReadOutcome.NOTHING_FOUND
        out = outcome or found
        failed = (_SOURCE,) if out is ReadOutcome.UNAVAILABLE else ()
        return Read(outcome=out, payload=payload, observed_at=self._clock(), source=_SOURCE,
                    scope=_SCOPE, failed_sources=failed, complete=not failed)

    def _unavailable(self, what: str, exc: Exception) -> Read[T]:
        log.error("music read failed: read=%s error=%s", what, type(exc).__name__)
        return self._read(None, outcome=ReadOutcome.UNAVAILABLE)

    async def _guarded(self, what: str, work: Callable[[], Awaitable[Read[T]]]) -> Read[T]:
        try:
            return await work()
        except Exception as exc:  # noqa: BLE001 — fail closed without logging what was asked
            return self._unavailable(what, exc)

    async def list(self, viewer: str, unit: str) -> Read[Page[ListView]]:
        """The unit's one list: an empty one when nothing was ever played there."""

        async def _work() -> Read[Page[ListView]]:
            if unit not in await self._member_units(viewer):
                return self._read(None)
            held = await self._store.held(unit) or Held(GroupMusic())
            m = held.music
            people = {s.added_by for s in ((m.now.song,) if m.now else ()) + m.next}
            people |= {m.player.person} if m.player else set()
            names = await self._names(frozenset(p for p in people if p))
            view = ListView(unit=unit, held=held, names=names, now=self._clock())
            return self._read(Page(items=(view,), order="unit"))

        return await self._guarded("lists", _work)

    async def history(
        self, viewer: str, unit: str, *, cursor: str | None, limit: int,
    ) -> Read[Page[SongView]]:
        """What the unit played, newest first, each once with who last added it."""
        try:
            after = None
            if cursor is not None:
                place = decode_cursor(cursor)
                after = (datetime.fromisoformat(place["at"]), str(place["id"]))
        except (InvalidCursorError, KeyError, TypeError, ValueError):
            return self._read(None)

        async def _work() -> Read[Page[SongView]]:
            if unit not in await self._member_units(viewer):
                return self._read(None)
            songs = await self._store.history(unit, after=after, limit=limit + 1)
            shown = songs[:limit]
            names = await self._names(frozenset(s.last_added_by for s in shown
                                                if s.last_added_by))
            last = shown[-1] if len(songs) > limit else None
            follow = (encode_cursor({"at": last.played_at.isoformat(), "id": last.id})
                      if last is not None and last.played_at is not None else None)
            items = tuple(SongView(s, names) for s in shown)
            return self._read(Page(items=items, order=_HISTORY_ORDER, next_cursor=follow))

        return await self._guarded("songs", _work)

    async def song(self, viewer: str, song_id: str) -> Read[SongView]:
        """One song of the viewer's units, with its loudness once its sound is fetched."""

        async def _work() -> Read[SongView]:
            song = await self._store.song(song_id)
            if song is None or song.unit not in await self._member_units(viewer):
                return self._read(None)
            added = song.last_added_by
            names = await self._names(frozenset((added,) if added else ()))
            return self._read(SongView(song, names, await self._store.sound(song.id)))

        return await self._guarded("song", _work)

    async def find(self, viewer: str, unit: str, words: str) -> Read[Page[SongView]]:
        """Songs for words or a link, as the track source answers; a song too long is left out.
        An empty answer does not prove there is nothing, so it is never complete."""

        async def _work() -> Read[Page[SongView]]:
            if unit not in await self._member_units(viewer):
                return self._read(None)
            if self._source is None:
                return self._read(None, outcome=ReadOutcome.UNAVAILABLE)
            found = [t for t in await self._source.find(words, FOUND_MAX * 2)
                     if 0 < t.seconds <= LONGEST_SECONDS][:FOUND_MAX]
            # The source took its time: whoever left the unit meanwhile is told nothing.
            if unit not in await self._member_units(viewer):
                return self._read(None)
            songs = await self._store.remember(unit, found)
            items = tuple(SongView(s, {}) for s in songs)
            return self._read(Page(items=items, order=_FOUND_ORDER, complete=bool(items)))

        return await self._guarded("queries", _work)

    async def picture(self, viewer: str, song_id: str) -> Read[SongBytes]:
        """The source's picture of a song found for the viewer's unit, which Nora asks for so the
        viewer's device does not."""

        async def _work() -> Read[SongBytes]:
            song = await self._store.song(song_id)
            if song is None or song.unit not in await self._member_units(viewer):
                return self._read(None)
            data = await self._source.picture(song.locator) if self._source else None
            # Asked again before the bytes go: the source took its time.
            if song.unit not in await self._member_units(viewer):
                return self._read(None)
            if data is None:
                return self._read(None, outcome=ReadOutcome.UNAVAILABLE)
            return self._read(SongBytes(data=data, sha256=hashlib.sha256(data).hexdigest()))

        return await self._guarded("pictures", _work)

    async def sound(self, viewer: str, key: str) -> Read[SongBytes]:
        """The sound of a song on the viewer's list: unavailable while it is on its way."""

        async def _work() -> Read[SongBytes]:
            song = await self._store.song(key)
            if song is None or song.unit not in await self._member_units(viewer):
                return self._read(None)
            held = await self._store.held(song.unit)
            m = held.music if held else GroupMusic()
            listed = {s.found.track for s in ((m.now.song,) if m.now else ()) + m.next}
            if song.id not in listed:
                return self._read(None)
            sound = await self._store.sound(song.id)
            if sound is None or self._blobs is None:
                return self._read(None, outcome=ReadOutcome.UNAVAILABLE)
            data = await self._blobs.get(key=sound.key)
            if data is None or hashlib.sha256(data).hexdigest() != sound.sha256:
                return self._read(None, outcome=ReadOutcome.UNAVAILABLE)
            # Asked again before the bytes go: the slow read above may outlast membership.
            if song.unit not in await self._member_units(viewer):
                return self._read(None)
            return self._read(SongBytes(data=data, sha256=sound.sha256))

        return await self._guarded("blobs", _work)
