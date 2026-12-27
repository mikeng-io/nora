"""Who may know what: the one check of `docs/design/principles.md`.

A record has `Sources`, a reader is an `Audience`, and `Audience.may_know` is the only place that
answers whether the one may be used before the other. A database read filters by the same two
values: a record's rooms are among `Audience.rooms`. A feature may refuse more, never allow more.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from nora.domain.lineage import (
    PORTAL,
    UNRESOLVED,
    Lineage,
    RenderRoom,
    RoomFacts,
    room_key,
)

__all__ = ["Audience", "Sources", "audience", "nobody_present", "sources"]


@dataclass(frozen=True, slots=True)
class Sources:
    """Where a record came from. The default is a record that does not say: nobody may know it."""

    #: Every room it was made from, by its reference.
    rooms: frozenset[str] = frozenset()
    #: Rooms it may not leave, because what it was made from there is not known.
    kept_to: frozenset[str] = frozenset()
    #: Something of it was given to the whole unit.
    unit: bool = False

    def __or__(self, other: Sources) -> Sources:
        """What is made from both; a source that is not known leaves the whole unknown."""
        if not (self.known and other.known):
            return Sources()
        return Sources(self.rooms | other.rooms, self.kept_to | other.kept_to,
                       self.unit or other.unit)

    @property
    def known(self) -> bool:
        return bool(self.rooms or self.kept_to or self.unit)


@dataclass(frozen=True, slots=True)
class Audience:
    """Who is present, as the rooms whose people they all are among."""

    #: Every reference of the room they are in; empty when nobody is present.
    here: frozenset[str]
    #: Every reference of a room that all of them are in, `here` included.
    rooms: frozenset[str]
    #: Each of them is known and in the unit, so what was given to it is theirs.
    in_unit: bool = False

    def may_know(self, record: Sources) -> bool:
        return (record.known and record.rooms <= self.rooms and record.kept_to <= self.here
                and (self.in_unit or not record.unit))


def sources(origin: str | None, raw_lineage: Any, *, given_to_unit: bool = False) -> Sources:
    """A record's sources from what it states. One that names its room and no source has that
    room; one that names neither was given to the unit, or is not known."""
    lineage = Lineage.from_json(raw_lineage, origin=origin)
    rooms, kept_to = set(), set()
    for entry in lineage.entries():
        room = entry.origin or origin
        if entry.reads or (room is None and entry.kind != UNRESOLVED):
            continue  # Its reads name the rooms, or it is a limit of another sort, about somebody.
        if room is None:
            return Sources()
        (kept_to if entry.kind == UNRESOLVED else rooms).add(room)
    if any(not entries for _, entries in lineage.sections):
        if origin is None:
            return Sources()
        kept_to.add(origin)
    if origin is not None and not lineage.sections:
        rooms.add(origin)
    return Sources(frozenset(rooms), frozenset(kept_to), given_to_unit)



def audience(target: RenderRoom, *, direct: frozenset[str]) -> Audience:
    """Who is present in `target`. `direct` holds every reference of a private chat."""
    here = target.room
    if here is None:
        return Audience(frozenset(), frozenset())
    own = _references(here)
    present = _present(target)
    if present is None:
        return Audience(own, own)
    private = bool(own & direct)
    shared = [
        room for room in target.rooms
        if room.unit == here.unit and room.persons is not None
        and present <= frozenset(target.canonical(p) for p in room.persons)
        # A private chat is open to nobody but its holder, in their own private chats.
        and (not _references(room) & direct or (private and len(room.persons) == 1))
    ]
    people = {target.canonical(p) for room in (here, *target.rooms) if room.unit == here.unit
              for p in room.persons or ()}
    return Audience(own, own | _unambiguous(shared, target.rooms), present <= people)


def nobody_present(rooms: Iterable[RoomFacts], unit: str, *, direct: frozenset[str]) -> Audience:
    """A pass over a unit's rooms together, and over no private chat."""
    every = tuple(room for room in rooms if room.unit == unit)
    return Audience(frozenset(), _unambiguous(
        [room for room in every if not _references(room) & direct], every), in_unit=True)


def _present(target: RenderRoom) -> frozenset[str] | None:
    """Whom the room names and who was seen in it; None when one may be somebody unknown."""
    room, live = target.room, target.live
    if room is None or room.persons is None or live is None or not live.everybody_known:
        return None
    return frozenset(target.canonical(p) for p in room.persons | live.person_ids)


def _references(room: RoomFacts) -> frozenset[str]:
    full = frozenset(room_key(room.platform, ref) for ref in room.ids)
    # A bare id never names a portal room: it would be somebody's own id.
    return full if room.platform == PORTAL else full | room.ids


def _unambiguous(chosen: Iterable[RoomFacts], every: Iterable[RoomFacts]) -> frozenset[str]:
    """The references of `chosen` that name no other room of `every` too."""
    named = Counter(ref for room in every for ref in _references(room))
    return frozenset(ref for room in chosen for ref in _references(room) if named[ref] == 1)
