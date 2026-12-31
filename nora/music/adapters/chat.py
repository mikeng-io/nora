"""A group's music as somebody asks for it in a chat: Nora makes the change in their name, by the
operations the page uses, and each change is an act of hers.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from nora.domain.api import OperationAnswer, OperationOutcome, ReadOutcome
from nora.domain.lineage import PLAY, ROW, Lineage, LineageEntry, room_key
from nora.domain.ports import MusicAsker, MusicToolOutcome
from nora.memory import ActAuthority, EffectRecorder, Outcome, note_sources
from nora.music.app.operations import Ask, Done, MusicOperations
from nora.music.app.reads import ListView, MusicReads
from nora.music.domain.model import FOUND_MAX, LONGEST_SECONDS, NEXT_MAX, OperationKind
from nora.music.domain.ports import MemberUnits, OpensUnit
from nora.music.domain.rules import PATIENCE, GroupMusic, Song

#: How many of the songs that come next are told.
UPCOMING = 10

_NOTHING_ON = MusicToolOutcome(status="nothing_found", note="Nothing is on the group's list.")
_NOT_REACHED = MusicToolOutcome(
    status="unavailable", note="The group's music can't be reached right now.")
_NOT_THEIRS = MusicToolOutcome(
    status="unavailable",
    note="A group's music is told and changed only where everybody is one of its people.")
_WHICH_GROUP = MusicToolOutcome(
    status="unavailable",
    note="It is not known here which group's music is meant. Say to ask in the group's own chat.")
#: The source answers nothing alike for no such song and when it could not be asked.
_NOTHING_CAME = MusicToolOutcome(
    status="unavailable",
    note=f"Nothing came back for that. There may be no such song of up to {LONGEST_SECONDS // 60} "
         "minutes, or the music service did not answer.")
_NONE_THERE = MusicToolOutcome(status="nothing_found", note="No song waits at that place now.")
_UNCERTAIN = MusicToolOutcome(status="unavailable", uncertain=True)
_NO_DEVICE = ("No device is playing it: say that somebody has to press Play here on the Music "
              "page, on the device the sound should come from.")
_PAUSED = "The music is paused."

_JUDGED = {OperationOutcome.COMPLETE: Outcome("done"),
           OperationOutcome.UNCERTAIN: Outcome("uncertain")}


@dataclass(frozen=True, slots=True)
class _Group:
    """Who asks, by their canonical id, in which unit and which room, and what may be read there."""

    person: str
    unit: str
    room: str
    reads: MusicReads


def _refused(answer: OperationAnswer[Done]) -> MusicToolOutcome:
    """Why nothing was changed, or that it is not known."""
    if answer.outcome is OperationOutcome.UNCERTAIN:
        return _UNCERTAIN
    reason = answer.payload.record.reason if answer.payload else None
    if reason == "no_such_list":
        return _NOT_THEIRS
    if reason == "list_full":
        return MusicToolOutcome(
            status="unavailable", note=f"The list is full: it holds {NEXT_MAX} songs.")
    if reason == "no_such_song":
        return MusicToolOutcome(status="nothing_found", note="That song can't be played.")
    return _NOT_REACHED


def _silence(music: GroupMusic, now: datetime) -> str:
    """Why no sound is heard though a song is on; empty when one is."""
    if music.now is None:
        return ""
    # A change starts the song's clock anew, so only the device's own word tells that it is there.
    if music.player is None or now - music.player.heard > PATIENCE:
        return _NO_DEVICE
    return _PAUSED if music.now.paused else ""


def _told_songs(music: GroupMusic) -> tuple[Song, ...]:
    return ((music.now.song,) if music.now else ()) + music.next[:UPCOMING]


def _whose_play(music: GroupMusic) -> Lineage | None:
    """Whose play the songs that are told are; None where nobody can say it."""
    whose, last = set[str | None](), None
    for place, song in enumerate((*reversed(music.before), *_told_songs(music))):
        last = song.added_by or last  # One that Nora picked is like the song before it.
        if place >= len(music.before):
            whose.add(last)
    people = [person for person in whose if person is not None]
    if len(people) < len(whose):
        return None
    return Lineage.of({ROW: (LineageEntry(PLAY, person) for person in people)})


def _titles(songs: tuple[Song, ...]) -> tuple[str, ...]:
    return tuple(s.found.title for s in songs[:UPCOMING])


def _how_many(added: int, behind: int) -> str:
    """What of a link was added, when that is not simply its one song."""
    if added < behind:
        return f"Only {added} of the {behind} songs could be added."
    if behind == FOUND_MAX:
        return f"The first {FOUND_MAX} songs behind the link were added; any after them were not."
    return f"{added} songs were added." if added > 1 else ""


def _told(*said: str) -> str:
    return " ".join(filter(None, said))


class GroupMusicInChat:
    """Satisfies `nora.domain.ports.GroupMusicBridge`."""

    def __init__(
        self, *, reads: Callable[[OpensUnit], MusicReads], operations: MusicOperations,
        member_units: MemberUnits, canonical_person: Callable[[str], Awaitable[str | None]],
        effects: EffectRecorder,
    ) -> None:
        self._reads = reads
        self._operations = operations
        self._member_units = member_units
        self._canonical_person = canonical_person
        self._effects = effects

    async def _group(self, asker: MusicAsker) -> _Group | MusicToolOutcome:
        """The chat's unit, or the only one its person is in; never one of several."""
        person = await self._canonical_person(asker.person_id) or asker.person_id
        unit = asker.unit
        if unit is None:
            units = await self._member_units(person)
            if len(units) != 1:
                return _WHICH_GROUP
            unit, = units
        # What is told is heard by everybody in the chat, and not by the asker alone.
        return _Group(person, unit, room_key(asker.platform, asker.conversation_id),
                      self._reads(lambda _person, asked: asker.opens(asked)))

    async def _view(self, group: _Group) -> ListView | MusicToolOutcome:
        read = await group.reads.list(group.person, group.unit)
        if read.payload is not None:
            return read.payload.items[0]
        return _NOT_THEIRS if read.outcome is ReadOutcome.NOTHING_FOUND else _NOT_REACHED

    async def _seen(
        self, asker: MusicAsker,
    ) -> tuple[_Group, ListView] | MusicToolOutcome:
        group = await self._group(asker)
        if isinstance(group, MusicToolOutcome):
            return group
        view = await self._view(group)
        return view if isinstance(view, MusicToolOutcome) else (group, view)

    async def _change(
        self, group: _Group, kind: OperationKind, *, song: str | None = None,
        entry: str | None = None,
    ) -> tuple[GroupMusic, datetime] | MusicToolOutcome:
        """The list after the change and the moment of it, or why there was none."""
        ask = Ask(id=str(uuid4()), kind=kind, unit=group.unit, song=song, entry=entry)
        answer = await self._effects.invoke(
            "music.group", f"group-music:{group.unit}", ask.id,
            ActAuthority(group.unit, group.person, room=group.room),
            lambda: self._operations.apply(group.person, ask),
            judge=lambda answer: _JUDGED.get(answer.outcome, Outcome("failed")),
        )
        if (answer.outcome is not OperationOutcome.COMPLETE or answer.payload is None
                or answer.payload.held is None):
            return _refused(answer)
        return answer.payload.held.music, answer.observed_at

    async def play(self, *, asker: MusicAsker, query_or_url: str) -> MusicToolOutcome:
        """Adds the first song found, or every one found behind a link."""
        group = await self._group(asker)
        if isinstance(group, MusicToolOutcome):
            return group
        words = query_or_url.strip()
        found = await group.reads.find(group.person, group.unit, words)
        if found.outcome is ReadOutcome.NOTHING_FOUND:
            return _NOT_THEIRS
        songs = [view.song for view in found.payload.items] if found.payload else []
        if not songs:
            return _NOT_REACHED if found.outcome is ReadOutcome.UNAVAILABLE else _NOTHING_CAME
        linked = words.startswith(("http://", "https://"))
        first = await self._change(group, "add", song=songs[0].id)
        if isinstance(first, MusicToolOutcome):
            return first
        added, more = 1, songs[1:] if linked else []
        for song in more:
            if isinstance(await self._change(group, "add", song=song.id), MusicToolOutcome):
                break
            added += 1
        music, now = first
        places = [i for i, s in enumerate(music.next, 1)
                  if s.found.track == songs[0].id and s.added_by == group.person]
        silence = _silence(music, now)
        if places:
            where = (f"It is number {places[-1]} of what comes next: say it waits, not that it is "
                     "playing.")
        else:
            where = "It is on the group's list." if silence else "It starts now."
        return MusicToolOutcome(
            status="ok", title=songs[0].title, queued=bool(places),
            note=_told(_how_many(added, len(more) + 1), where, silence))

    async def skip(self, *, asker: MusicAsker) -> MusicToolOutcome:
        seen = await self._seen(asker)
        if isinstance(seen, MusicToolOutcome):
            return seen
        group, view = seen
        if (skipped := view.held.music.now) is None:
            return _NOTHING_ON
        after = await self._change(group, "go_past", entry=skipped.song.id)
        if isinstance(after, MusicToolOutcome):
            return after
        music, now = after
        on = (music.now.song,) if music.now else ()
        said = ("The title is the song that was skipped; the first of next is on now." if on
                else "The title is the song that was skipped, and nothing follows it yet.")
        return MusicToolOutcome(
            status="ok", title=skipped.song.found.title, note=_told(said, _silence(music, now)),
            upcoming=_titles((*on, *music.next)))

    async def top(self, *, asker: MusicAsker, position: int) -> MusicToolOutcome:
        seen = await self._seen(asker)
        if isinstance(seen, MusicToolOutcome):
            return seen
        group, view = seen
        waiting = view.held.music.next
        if not 1 <= position <= len(waiting):
            return _NONE_THERE
        song = waiting[position - 1]
        after = await self._change(group, "put_next", entry=song.id)
        if isinstance(after, MusicToolOutcome):
            return after
        music, now = after
        # Somebody may have skipped to it or taken it off since the list was read.
        if not music.next or music.next[0].id != song.id:
            return _NONE_THERE
        return MusicToolOutcome(
            status="ok", title=song.found.title, note=_silence(music, now))

    async def stop(self, *, asker: MusicAsker) -> MusicToolOutcome:
        return await self._sounding(asker, "pause")

    async def resume(self, *, asker: MusicAsker) -> MusicToolOutcome:
        return await self._sounding(asker, "resume")

    async def _sounding(self, asker: MusicAsker, kind: OperationKind) -> MusicToolOutcome:
        seen = await self._seen(asker)
        if isinstance(seen, MusicToolOutcome):
            return seen
        group, view = seen
        if view.held.music.now is None:
            return _NOTHING_ON
        after = await self._change(group, kind)
        if isinstance(after, MusicToolOutcome):
            return after
        music, now = after
        if music.now is None:
            return _NOTHING_ON
        note = ("It is paused, and the list is kept." if kind == "pause"
                else _silence(music, now))
        return MusicToolOutcome(status="ok", title=music.now.song.found.title, note=note)

    async def status(self, *, asker: MusicAsker) -> MusicToolOutcome:
        seen = await self._seen(asker)
        if isinstance(seen, MusicToolOutcome):
            return seen
        view = seen[1]
        music = view.held.music
        if music.now is None:
            return _NOTHING_ON
        note_sources(_whose_play(music))
        return MusicToolOutcome(
            status="ok", title=music.now.song.found.title, note=_silence(music, view.now),
            upcoming=_titles(music.next))
