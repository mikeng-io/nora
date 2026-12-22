"""The rules of a group's music: one device plays, everyone adds, and it goes on by itself.

`portal/src/music/queue.ts` holds the same rules for the sample; `tests/fixtures/group_music.json`
is run by both.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta

# How long the device that plays may be silent before the others are told.
PATIENCE = timedelta(seconds=12)
KEPT = 100


@dataclass(frozen=True, slots=True)
class Found:
    """A song somebody could add. `track` is what its sound is asked for by."""

    track: str
    title: str
    by: str | None
    seconds: int


@dataclass(frozen=True, slots=True)
class Song:
    """A song that was added. Nobody added the one picked when nothing else is waiting."""

    id: str
    found: Found
    added_by: str | None


@dataclass(frozen=True, slots=True)
class Sounding:
    song: Song
    at: float
    as_of: datetime
    paused: bool = False


@dataclass(frozen=True, slots=True)
class Player:
    device: str
    person: str
    heard: datetime


@dataclass(frozen=True, slots=True)
class GroupMusic:
    """What a group plays. `turn` grows with every change, so an overtaken answer can be told."""

    turn: int = 0
    now: Sounding | None = None
    next: tuple[Song, ...] = ()
    before: tuple[Song, ...] = ()
    player: Player | None = None

    @property
    def wants_more(self) -> bool:
        """Nobody has added what comes after this song."""
        return self.now is not None and not self.next

    def _heard(self) -> datetime | None:
        times = [t for t in (self.player and self.player.heard, self.now and self.now.as_of) if t]
        return max(times, default=None)

    def reached(self, now: datetime) -> float:
        """Where the song is: it moves only while a device plays it, and no further than that
        device was heard."""
        if self.now is None:
            return 0.0
        heard = self._heard()
        if self.now.paused or self.player is None or heard is None:
            return self.now.at
        gone = (min(now, heard + PATIENCE) - self.now.as_of).total_seconds()
        return min(float(self.now.song.found.seconds), self.now.at + max(0.0, gone))

    def quiet(self, now: datetime) -> bool:
        """The device that plays has not been heard from; one that is paused has nothing to say."""
        heard = self._heard()
        if self.player is None or heard is None or (self.now is not None and self.now.paused):
            return False
        return now - heard > PATIENCE

    def _next_turn(self) -> GroupMusic:
        return replace(self, turn=self.turn + 1)

    def _known(self, song_id: str) -> bool:
        current = (self.now.song,) if self.now else ()
        return any(s.id == song_id for s in (*current, *self.next, *self.before))

    def add(self, song: Song, now: datetime) -> GroupMusic:
        """What a person chose goes after every song a person chose: before what was picked for
        them, unless somebody moved a pick up."""
        if self._known(song.id):
            return self
        if self.now is None:
            return replace(self._next_turn(), now=Sounding(song, 0.0, now))
        chosen = [i for i, s in enumerate(self.next) if s.added_by is not None]
        at = chosen[-1] + 1 if chosen else 0
        return replace(self._next_turn(), next=(*self.next[:at], song, *self.next[at:]))

    def pick(self, song: Song) -> GroupMusic:
        """Puts a pick at the end, unless somebody added a song since it was looked for."""
        return replace(self._next_turn(), next=(song,)) if self.wants_more else self

    def go_past(self, song_id: str, now: datetime) -> GroupMusic:
        """Goes on from this song, ended or skipped. Two who skip at once skip one song."""
        if self.now is None or self.now.song.id != song_id:
            return self
        first = Sounding(self.next[0], 0.0, now) if self.next else None
        before = (self.now.song, *self.before)[:KEPT]
        return replace(self._next_turn(), now=first, next=self.next[1:], before=before)

    def stand_aside(self, ready: str, now: datetime) -> GroupMusic:
        """What should sound has not come, so a song that is here goes first and it stays next."""
        song = next((s for s in self.next if s.id == ready), None)
        if self.now is None or song is None:
            return self
        rest = tuple(s for s in self.next if s is not song)
        return replace(self._next_turn(), now=Sounding(song, 0.0, now, self.now.paused),
                       next=(self.now.song, *rest))

    def _told_late(self, device: str | None) -> bool:
        """Done on a device that no longer plays: nothing to the one that plays by then."""
        return device is not None and (self.player is None or self.player.device != device)

    def pause(self, now: datetime, device: str | None = None) -> GroupMusic:
        """Pauses what sounds; `device` when it was done on the device that plays."""
        if self.now is None or self.now.paused or self._told_late(device):
            return self
        held = replace(self.now, at=self.reached(now), as_of=now, paused=True)
        return replace(self._next_turn(), now=held)

    def resume(self, now: datetime, device: str | None = None) -> GroupMusic:
        """Resumes what sounds; `device` when it was done on the device that plays."""
        if self.now is None or not self.now.paused or self._told_late(device):
            return self
        return replace(self._next_turn(), now=replace(self.now, as_of=now, paused=False))

    def put_next(self, song_id: str) -> GroupMusic:
        song = next((s for s in self.next if s.id == song_id), None)
        if song is None:
            return self
        rest = tuple(s for s in self.next if s is not song)
        return replace(self._next_turn(), next=(song, *rest))

    def remove(self, song_id: str) -> GroupMusic:
        rest = tuple(s for s in self.next if s.id != song_id)
        return self if len(rest) == len(self.next) else replace(self._next_turn(), next=rest)

    def play_on(self, device: str, person: str, now: datetime) -> GroupMusic:
        """Makes this the device that plays, from where the song was."""
        sounding = self.now and replace(self.now, at=self.reached(now), as_of=now, paused=False)
        return replace(self._next_turn(), now=sounding, player=Player(device, person, now))

    def stop_on(self, device: str, now: datetime) -> GroupMusic:
        if self.player is None or self.player.device != device:
            return self
        sounding = self.now and replace(self.now, at=self.reached(now), as_of=now)
        return replace(self._next_turn(), now=sounding, player=None)

    def report(self, device: str, song_id: str, at: float, now: datetime) -> GroupMusic:
        """The device that plays says where it is. Any other no longer decides anything."""
        if self.player is None or self.player.device != device:
            return self
        sounding = self.now
        if sounding and sounding.song.id == song_id and not sounding.paused:
            within = min(max(0.0, at), float(sounding.song.found.seconds))
            sounding = replace(sounding, at=within, as_of=now)
        return replace(self._next_turn(), now=sounding, player=replace(self.player, heard=now))
