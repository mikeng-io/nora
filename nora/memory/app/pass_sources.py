"""What a pass looked into. What it makes is made from that, so it keeps these sources: all of what
its tools answered, and the rooms alone of what it was shown without having looked."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from nora.domain.lineage import (
    ACQUAINTANCE,
    FACE,
    MESSAGE,
    PERCEPTION,
    PLAY,
    PRESENCE,
    ROW,
    SOCIAL,
    Lineage,
    LineageEntry,
    message,
    said,
    unresolved,
)

#: What says something of a person, and nothing of a room where it names none.
_OF_A_PERSON = frozenset({PRESENCE, PLAY, SOCIAL})


@dataclass(slots=True)
class LookedInto:
    #: Where what cannot say its sources stays; None in a pass over a whole unit.
    room: str | None
    entries: set[LineageEntry] = field(default_factory=set)
    #: Each thing put before the model, by all of its limits, and those of them a tool brought.
    records: set[Lineage] = field(default_factory=set)
    looked_up: set[Lineage] = field(default_factory=set)
    #: Whether something came without saying where it is from.
    untold: bool = False


@dataclass(slots=True)
class Told:
    """Whether a read has said where its answer is from."""

    sources: bool = False


_looked: ContextVar[LookedInto | None] = ContextVar("pass_looked_into", default=None)
_told: ContextVar[Told | None] = ContextVar("read_told_its_sources", default=None)


@contextmanager
def gathering(room: str | None, *, before: Lineage | None = None) -> Iterator[None]:
    """Gather for one pass in `room`. `before`: what the pass that asked for it had looked into."""
    held = LookedInto(room, {message(room)} if room is not None else set())
    if before is not None:
        held.entries |= _sources(before, room)
        held.records.add(_known(before, room))
    # A pass that a tool starts is not one of that tool's reads.
    token, told = _looked.set(held), _told.set(None)
    try:
        yield
    finally:
        _told.reset(told)
        _looked.reset(token)


@contextmanager
def one_read() -> Iterator[Told]:
    """One read, which can be asked afterwards whether it told its sources."""
    told = Told()
    token = _told.set(told)
    try:
        yield told
    finally:
        _told.reset(token)


def note_sources(*made_from: Lineage | None) -> None:
    """Note what the pass is given now, each by its sources. None, or a lineage without a section,
    is not known; one whose section is empty rests on nothing."""
    if (told := _told.get()) is not None:
        told.sources = True
    _note(made_from, looked_up=told is not None)


def note_looked_up(*made_from: Lineage | None) -> None:
    """Note what was looked up for this pass outside of any read of its own, by all its limits."""
    _note(made_from, looked_up=True)


def note_beside(*made_from: Lineage | None) -> None:
    """Note what an answer shows beside what was looked for: it counts as shown unasked. With
    nothing given, the answer rests on nothing."""
    if (told := _told.get()) is not None:
        told.sources = True
    _note(made_from, looked_up=False)


def _note(made_from: Iterable[Lineage | None], *, looked_up: bool) -> None:
    if (held := _looked.get()) is None:
        return
    for lineage in made_from:
        entries, known = _sources(lineage, held.room), _known(lineage, held.room)
        held.entries |= entries if looked_up else _rooms(entries, held.room)
        held.untold = held.untold or lineage is None or not lineage.sections
        held.records.add(known)
        if looked_up:
            held.looked_up.add(known)


def note_rooms(rooms: Iterable[str]) -> None:
    """Note work done in `rooms` that keeps no other sources of its own."""
    note_sources(Lineage.of({ROW: map(message, rooms)}), None)


def _sources(lineage: Lineage | None, room: str | None) -> frozenset[LineageEntry]:
    if lineage is None or not lineage.sections:
        return frozenset({unresolved(room)})
    return frozenset(entry for _, entries in lineage.sections for entry in entries)


def _known(lineage: Lineage | None, room: str | None) -> Lineage:
    return Lineage.of({ROW: _sources(lineage, room)})


def _rooms(entries: frozenset[LineageEntry], room: str | None) -> frozenset[LineageEntry]:
    """The rooms that `entries` and what they had read are from, and nothing else of them."""
    found = set[LineageEntry]()
    for entry in Lineage.of({ROW: entries}).entries():
        if entry.kind in _OF_A_PERSON or (entry.kind in (FACE, PERCEPTION) and entry.reads):
            found |= {message(entry.origin)} if entry.origin is not None else set()
        elif entry.kind in (MESSAGE, FACE) and entry.origin is not None:
            found.add(message(entry.origin))
        elif entry.kind != ACQUAINTANCE:  # That one says of whom, and never from where.
            found.add(unresolved(entry.origin or room))
    return frozenset(found)


def looking() -> Callable[[], Lineage | None]:
    """How to ask, from anywhere and also once it has ended, what this pass was shown so far."""
    held = _looked.get()
    # What is made of it, a document, a file or a job, is not words, whatever it was made from.
    return lambda: None if held is None else Lineage.of({ROW: held.entries}).plain()


def looked_into() -> Lineage | None:
    """The sources of all this pass was shown so far; None where nothing gathers them."""
    return looking()()


@dataclass(frozen=True, slots=True)
class BeforeTheModel:
    """All that a pass was shown so far, each thing by all of its limits."""

    records: frozenset[Lineage]
    #: Whether some of it did not say where it is from. It was for those who were there.
    untold: bool


def before_the_model() -> BeforeTheModel | None:
    """What this pass was shown; None where nothing gathers it."""
    held = _looked.get()
    return None if held is None else BeforeTheModel(frozenset(held.records), held.untold)


def all_shown() -> Lineage | None:
    """What anything this pass keeps of its own work is made from: its room and all it was shown so
    far. What was shown unasked and did not say where it is from was told to that room. None for a
    pass over a whole unit, whose work names no room and is open to no reader."""
    held = _looked.get()
    if held is None or held.room is None:
        return None
    shown = frozenset[LineageEntry]().union(*map(_entries, held.records))
    asked = frozenset[LineageEntry]().union(*map(_entries, held.looked_up))
    told_here = (shown - {unresolved(held.room)}) | {message(held.room)}
    return Lineage.of({ROW: told_here | asked}).plain()


def _entries(lineage: Lineage) -> frozenset[LineageEntry]:
    return _sources(lineage, None)


def looked_up(asked_in: Collection[str] = ()) -> Lineage | None:
    """The sources of what this pass looked up itself, without the room it was asked in, under
    any of its references: whoever asks there may carry their own words across. None where nothing
    gathers them."""
    held = _looked.get()
    if held is None:
        return None
    here = {source(room) for room in (held.room, *asked_in) if room is not None
            for source in (message, said)}
    return Lineage.of({ROW: frozenset[LineageEntry]().union(*(
        _sources(lineage, held.room) for lineage in held.looked_up)) - here})
