"""A group's music as somebody asks for it in a chat: Nora makes the change in their name, by the
operations the page uses, and each change is an act of hers. Who may change it is a question of
access; whether the list is told of is one of Clearance, for everybody in the chat hears it.
"""

from __future__ import annotations

import logging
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

log = logging.getLogger("nora.music.chat")

#: How many of the songs that come next are told.
UPCOMING = 10

_NOTHING_ON = MusicToolOutcome(status="nothing_found", note="Nothing is on the group's list.")
_NOT_REACHED = MusicToolOutcome(
    status="unavailable", note="The group's music can't be reached right now.")
_NOT_THEIRS = MusicToolOutcome(
    status="unavailable", note="Only people of this group can change its music.")
_NOT_TOLD = MusicToolOutcome(
    status="unavailable",
    note="What a group listens to is told only where everybody is one of its people. One of them "
         "can still change it here.")
_WHICH_GROUP = MusicToolOutcome(
    status="unavailable",
    note="It is not known here which group's music is meant. Say to ask in the group's own chat.")
#: The source answers nothing alike for no such song and when it could not be asked.
_NOTHING_CAME = MusicToolOutcome(
    status="unavailable",
    note=f"Nothing came back for that. There may be no such song of up to {LONGEST_SECONDS // 60} "
         "minutes, or the music service did not answer.")
_NONE_THERE = MusicToolOutcome(status="nothing_found", note="No song waits at that place now.")
_NOT_PLAYABLE = MusicToolOutcome(status="nothing_found", note="That song can't be played.")
_UNCERTAIN = MusicToolOutcome(status="unavailable", uncertain=True)
#: Why nothing was changed, where that says nothing of the list.
_OF_THE_ASK = frozenset({
    _NOT_REACHED, _NOT_THEIRS, _WHICH_GROUP, _NOTHING_CAME, _NOT_PLAYABLE, _UNCERTAIN})
_NOTHING_CHANGED = "Nothing was changed. Why can't be told here."
_IF_SILENT = ("If no music is heard, somebody has to press Play here on the Music page, on the "
              "device the sound should come from.")
#: What was done, where the list is not told of.
_DONE_ALONE: dict[OperationKind, str] = {
    "add": f"It was added to the group's list. {_IF_SILENT}",
    "go_past": "The song was skipped. Which it was and what follows can't be told here.",
    "put_next": "The song at that place comes next now. Which it is can't be told here.",
    "pause": "The music is paused, and the list is kept.",
    "resume": f"The music goes on. {_IF_SILENT}",
}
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


@dataclass(frozen=True, slots=True)
class _Done:
    """A change that was made: all that can be said of it, and only what the asker did."""

    full: MusicToolOutcome
    alone: MusicToolOutcome
    whose: Lineage | None


def _done(
    kind: OperationKind, full: MusicToolOutcome, music: GroupMusic, *, asked: str | None = None,
    also: str = "", past: int = 0,
) -> _Done:
    """`asked` is the song the asker named, and `past` how many that were played are told of."""
    alone = MusicToolOutcome(status="ok", title=asked, note=_told(also, _DONE_ALONE[kind]))
    return _Done(full, alone, _whose_play(music, past))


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
        return _NOT_PLAYABLE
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


def _whose_play(music: GroupMusic, past: int = 0) -> Lineage | None:
    """Whose play the songs that are told are; None where nobody can say it."""
    whose, last = set[str | None](), None
    for place, song in enumerate((*reversed(music.before), *_told_songs(music))):
        last = song.added_by or last  # One that Nora picked is like the song before it.
        if place >= len(music.before) - past:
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

    async def _group(self, asker: MusicAsker, opens: OpensUnit) -> _Group | MusicToolOutcome:
        """The chat's unit, or the only one its person is in; never one of several."""
        person = await self._canonical_person(asker.person_id) or asker.person_id
        unit = asker.unit
        if unit is None:
            units = await self._member_units(person)
            if len(units) != 1:
                return _WHICH_GROUP
            unit, = units
        return _Group(person, unit, room_key(asker.platform, asker.conversation_id),
                      self._reads(opens))

    async def _member(self, person: str, unit: str) -> bool:
        return unit in await self._member_units(person)

    async def _tells(self, asker: MusicAsker, unit: str) -> bool:
        """Whether the list may be told of; a change that was made is said either way."""
        try:
            return await asker.opens(unit)
        except Exception as exc:  # noqa: BLE001 — nobody could tell, so it is not told
            log.error("who hears of a group's music was not read: %s", type(exc).__name__)
            return False

    async def _changed(
        self, asker: MusicAsker,
        change: Callable[[_Group], Awaitable[_Done | MusicToolOutcome]],
    ) -> MusicToolOutcome:
        """Makes a change for one of the group's people, and says of it what may be heard there."""
        group = await self._group(asker, self._member)
        if isinstance(group, MusicToolOutcome):
            return group
        if not await self._member(group.person, group.unit):
            return _NOT_THEIRS
        done = await change(group)
        if isinstance(done, MusicToolOutcome):
            if done in _OF_THE_ASK or await self._tells(asker, group.unit):
                return done
            return MusicToolOutcome(status=done.status, note=_NOTHING_CHANGED)
        if not await self._tells(asker, group.unit):
            return done.alone
        note_sources(done.whose)
        return done.full

    async def _view(self, group: _Group) -> ListView | MusicToolOutcome:
        read = await group.reads.list(group.person, group.unit)
        if read.payload is not None:
            return read.payload.items[0]
        return _NOT_TOLD if read.outcome is ReadOutcome.NOTHING_FOUND else _NOT_REACHED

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
        return await self._changed(asker, lambda group: self._add(group, query_or_url.strip()))

    async def _add(self, group: _Group, words: str) -> _Done | MusicToolOutcome:
        found = await group.reads.find(group.person, group.unit, words)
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
        silence, many = _silence(music, now), _how_many(added, len(more) + 1)
        if places:
            where = (f"It is number {places[-1]} of what comes next: say it waits, not that it is "
                     "playing.")
        else:
            where = "It is on the group's list." if silence else "It starts now."
        title = songs[0].title
        return _done("add", MusicToolOutcome(
            status="ok", title=title, queued=bool(places), note=_told(many, where, silence)),
            music, asked=title, also=many)

    async def skip(self, *, asker: MusicAsker) -> MusicToolOutcome:
        return await self._changed(asker, self._skip)

    async def _skip(self, group: _Group) -> _Done | MusicToolOutcome:
        view = await self._view(group)
        if isinstance(view, MusicToolOutcome):
            return view
        if (skipped := view.held.music.now) is None:
            return _NOTHING_ON
        after = await self._change(group, "go_past", entry=skipped.song.id)
        if isinstance(after, MusicToolOutcome):
            return after
        music, now = after
        on = (music.now.song,) if music.now else ()
        said = ("The title is the song that was skipped; the first of next is on now." if on
                else "The title is the song that was skipped, and nothing follows it yet.")
        return _done("go_past", MusicToolOutcome(
            status="ok", title=skipped.song.found.title, note=_told(said, _silence(music, now)),
            upcoming=_titles((*on, *music.next))), music, past=1)

    async def top(self, *, asker: MusicAsker, position: int) -> MusicToolOutcome:
        return await self._changed(asker, lambda group: self._put_next(group, position))

    async def _put_next(self, group: _Group, position: int) -> _Done | MusicToolOutcome:
        view = await self._view(group)
        if isinstance(view, MusicToolOutcome):
            return view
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
        return _done("put_next", MusicToolOutcome(
            status="ok", title=song.found.title, note=_silence(music, now)), music)

    async def stop(self, *, asker: MusicAsker) -> MusicToolOutcome:
        return await self._changed(asker, lambda group: self._sounding(group, "pause"))

    async def resume(self, *, asker: MusicAsker) -> MusicToolOutcome:
        return await self._changed(asker, lambda group: self._sounding(group, "resume"))

    async def _sounding(self, group: _Group, kind: OperationKind) -> _Done | MusicToolOutcome:
        view = await self._view(group)
        if isinstance(view, MusicToolOutcome):
            return view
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
        return _done(kind, MusicToolOutcome(
            status="ok", title=music.now.song.found.title, note=note), music)

    async def status(self, *, asker: MusicAsker) -> MusicToolOutcome:
        group = await self._group(asker, lambda _person, unit: asker.opens(unit))
        if isinstance(group, MusicToolOutcome):
            return group
        view = await self._view(group)
        if isinstance(view, MusicToolOutcome):
            return view
        music = view.held.music
        if music.now is None:
            return _NOTHING_ON
        note_sources(_whose_play(music))
        return MusicToolOutcome(
            status="ok", title=music.now.song.found.title, note=_silence(music, view.now),
            upcoming=_titles(music.next))
