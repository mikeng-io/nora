"""What a pass looked into. What it makes is made from that, so it keeps these sources: all of what
its tools answered, and the rooms alone of what it was shown without having looked."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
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
    unresolved,
)

#: What says something of a person, and nothing of a room where it names none.
_OF_A_PERSON = frozenset({PRESENCE, PLAY, SOCIAL})


@dataclass(slots=True)
class LookedInto:
    #: Where what cannot say its sources stays; None in a pass over a whole unit.
    room: str | None
    entries: set[LineageEntry] = field(default_factory=set)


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
    if (held := _looked.get()) is None:
        return
    for lineage in made_from:
        entries = _sources(lineage, held.room)
        held.entries |= entries if told is not None else _rooms(entries, held.room)


def note_rooms(rooms: Iterable[str]) -> None:
    """Note work done in `rooms` that keeps no other sources of its own."""
    note_sources(Lineage.of({ROW: map(message, rooms)}), None)


def _sources(lineage: Lineage | None, room: str | None) -> frozenset[LineageEntry]:
    if lineage is None or not lineage.sections:
        return frozenset({unresolved(room)})
    return frozenset(entry for _, entries in lineage.sections for entry in entries)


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


def looked_into() -> Lineage | None:
    """The sources of all this pass was shown so far; None where nothing gathers them."""
    held = _looked.get()
    return None if held is None else Lineage.of({ROW: held.entries})
