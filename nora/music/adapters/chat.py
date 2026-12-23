"""A group's music as somebody asks for it in a chat: Nora makes the change in their name, by the
operations the page uses, and each change is an act of hers.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from nora.domain.api import OperationAnswer, OperationOutcome, ReadOutcome
from nora.domain.lineage import room_key
from nora.domain.ports import MusicAsker, MusicToolOutcome
from nora.memory import ActAuthority, EffectRecorder, Outcome
from nora.music.app.operations import Ask, Done, MusicOperations
from nora.music.app.reads import ListView, MusicReads
from nora.music.domain.model import LONGEST_SECONDS, NEXT_MAX, OperationKind
from nora.music.domain.ports import MemberUnits
from nora.music.domain.rules import GroupMusic

#: How many of the songs that come next are told.
UPCOMING = 10

_NOTHING_ON = MusicToolOutcome(status="nothing_found", note="Nothing is on the group's list.")
_NOT_REACHED = MusicToolOutcome(
    status="unavailable", note="The group's music can't be reached right now.")
_NOT_THEIRS = MusicToolOutcome(
    status="unavailable", note="Only people of this group can hear about or change its music.")
_WHICH_GROUP = MusicToolOutcome(
    status="unavailable",
    note="This chat belongs to no one group, so it is not known whose music is meant. Say to ask "
         "in the group's own chat.")
_UNCERTAIN = MusicToolOutcome(
    status="unavailable",
    note="It is not known whether that was done. Read what is on before trying again.")
_NO_DEVICE = ("No device is playing it: say that somebody has to press Play here on the Music "
              "page, on the device the sound should come from.")
_PAUSED = "The music is paused."

_JUDGED = {OperationOutcome.COMPLETE: Outcome("done"),
           OperationOutcome.UNCERTAIN: Outcome("uncertain")}


@dataclass(frozen=True, slots=True)
class _Group:
    """Who asks, by their canonical id, in which unit and which room."""

    person: str
    unit: str
    room: str


def _refused(answer: OperationAnswer[Done]) -> MusicToolOutcome | None:
    """Why nothing was changed; None when it was."""
    if answer.outcome is OperationOutcome.COMPLETE:
        return None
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
    if music.player is None or music.quiet(now):
        return _NO_DEVICE
    return _PAUSED if music.now is not None and music.now.paused else ""


class GroupMusicInChat:
    """Satisfies `nora.domain.ports.GroupMusicBridge`."""

    def __init__(
        self, *, reads: MusicReads, operations: MusicOperations, member_units: MemberUnits,
        canonical_person: Callable[[str], Awaitable[str | None]], effects: EffectRecorder,
    ) -> None:
        self._reads = reads
        self._operations = operations
        self._member_units = member_units
        self._canonical_person = canonical_person
        self._effects = effects

    async def _group(self, asker: MusicAsker) -> _Group | MusicToolOutcome:
        """The chat's unit, or the only one its person is in; never one of several."""
        person = await self._canonical_person(asker.person_id) or asker.person_id
        units = await self._member_units(person)
        room = room_key(asker.platform, asker.conversation_id)
        if asker.unit is not None:
            return _Group(person, asker.unit, room) if asker.unit in units else _NOT_THEIRS
        return _Group(person, units[0], room) if len(units) == 1 else _WHICH_GROUP

    async def _view(self, group: _Group) -> ListView | MusicToolOutcome:
        read = await self._reads.list(group.person, group.unit)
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
    ) -> OperationAnswer[Done]:
        ask = Ask(id=str(uuid4()), kind=kind, unit=group.unit, song=song, entry=entry)
        return await self._effects.invoke(
            "music.group", f"group-music:{group.unit}", ask.id,
            ActAuthority(group.unit, group.person, room=group.room),
            lambda: self._operations.apply(group.person, ask),
            judge=lambda answer: _JUDGED.get(answer.outcome, Outcome("failed")),
        )

    async def play(self, *, asker: MusicAsker, query_or_url: str) -> MusicToolOutcome:
        """Adds the first song found, or every one found behind a link."""
        group = await self._group(asker)
        if isinstance(group, MusicToolOutcome):
            return group
        words = query_or_url.strip()
        found = await self._reads.find(group.person, group.unit, words)
        if found.outcome is ReadOutcome.UNAVAILABLE:
            return _NOT_REACHED
        songs = [view.song for view in found.payload.items] if found.payload else []
        if not songs:
            return MusicToolOutcome(
                status="nothing_found",
                note=f"No song of up to {LONGEST_SECONDS // 60} minutes was found for that.")
        if not words.startswith(("http://", "https://")):
            songs = songs[:1]
        first = await self._change(group, "add", song=songs[0].id)
        if (refused := _refused(first)) is not None:
            return refused
        added = 1
        for song in songs[1:]:
            if _refused(await self._change(group, "add", song=song.id)) is not None:
                break
            added += 1
        held = first.payload.held if first.payload else None
        if held is None:
            return _UNCERTAIN
        places = [i for i, s in enumerate(held.music.next, 1)
                  if s.found.track == songs[0].id and s.added_by == group.person]
        said = [f"{added} songs were added."] if added > 1 else []
        if places:
            said.append(f"It is number {places[-1]} of what comes next: say it waits, not that "
                        "it is playing.")
        silence = _silence(held.music, first.observed_at)
        if not places:
            said.append("It is on the group's list." if silence else "It starts now.")
        said.append(silence)
        return MusicToolOutcome(status="ok", title=songs[0].title, queued=bool(places),
                                note=" ".join(filter(None, said)))

    async def skip(self, *, asker: MusicAsker) -> MusicToolOutcome:
        seen = await self._seen(asker)
        if isinstance(seen, MusicToolOutcome):
            return seen
        group, view = seen
        if (now := view.held.music.now) is None:
            return _NOTHING_ON
        answer = await self._change(group, "go_past", entry=now.song.id)
        return _refused(answer) or MusicToolOutcome(status="ok", title=now.song.found.title)

    async def top(self, *, asker: MusicAsker, position: int) -> MusicToolOutcome:
        seen = await self._seen(asker)
        if isinstance(seen, MusicToolOutcome):
            return seen
        group, view = seen
        waiting = view.held.music.next
        if not 1 <= position <= len(waiting):
            return MusicToolOutcome(status="nothing_found", note="No song waits at that place.")
        song = waiting[position - 1]
        answer = await self._change(group, "put_next", entry=song.id)
        return _refused(answer) or MusicToolOutcome(status="ok", title=song.found.title)

    async def stop(self, *, asker: MusicAsker) -> MusicToolOutcome:
        return await self._sounding(asker, "pause")

    async def resume(self, *, asker: MusicAsker) -> MusicToolOutcome:
        return await self._sounding(asker, "resume")

    async def _sounding(self, asker: MusicAsker, kind: OperationKind) -> MusicToolOutcome:
        seen = await self._seen(asker)
        if isinstance(seen, MusicToolOutcome):
            return seen
        group, view = seen
        if (now := view.held.music.now) is None:
            return _NOTHING_ON
        if (refused := _refused(await self._change(group, kind))) is not None:
            return refused
        if kind == "pause":
            note = "It is paused, and the list is kept."
        else:
            note = "" if view.held.music.player else _NO_DEVICE
        return MusicToolOutcome(status="ok", title=now.song.found.title, note=note)

    async def status(self, *, asker: MusicAsker) -> MusicToolOutcome:
        seen = await self._seen(asker)
        if isinstance(seen, MusicToolOutcome):
            return seen
        view = seen[1]
        music = view.held.music
        if music.now is None:
            return _NOTHING_ON
        return MusicToolOutcome(
            status="ok", title=music.now.song.found.title, note=_silence(music, view.now),
            upcoming=tuple(s.found.title for s in music.next[:UPCOMING]))
