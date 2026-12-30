"""What a pass looked into: where everything came from that was put before the model or returned by
a tool so far. What the pass makes is made from that, so it keeps these sources."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from nora.domain.lineage import ROW, Lineage, LineageEntry, message, unresolved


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
    token = _looked.set(held)
    try:
        if before is not None:
            note_sources(before)
        yield
    finally:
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
    """Note what the pass is shown now, each by its sources. None, or a lineage without a section,
    is not known; one whose section is empty rests on nothing."""
    if (told := _told.get()) is not None:
        told.sources = True
    held = _looked.get()
    if held is None:
        return
    for lineage in made_from:
        if lineage is None or not lineage.sections:
            held.entries.add(unresolved(held.room))
        else:
            held.entries.update(e for _, entries in lineage.sections for e in entries)


def looked_into() -> Lineage | None:
    """The sources of all this pass was shown so far; None where nothing gathers them."""
    held = _looked.get()
    return None if held is None else Lineage.of({ROW: held.entries})
