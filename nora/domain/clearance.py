"""Clearance: who may know what, by docs/design/principles.md, and by nothing else.
It holds no data and opens no store. The readers of an answer are given a `Clearance`; a store
searches within its rooms, and each record that was found is asked about again (`permits`)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from nora.domain.lineage import (
    FACE,
    MESSAGE,
    PERCEPTION,
    PLAY,
    PORTAL,
    PRESENCE,
    SOCIAL,
    Lineage,
    LineageEntry,
    RenderRoom,
    RoomFacts,
    split_room,
    unresolved,
)

__all__ = ["Clearance", "for_nobody", "for_oneself", "for_room"]

#: What somebody gave to the whole unit, in rows that name no room.
_GIVEN_TO_THE_UNIT = frozenset({
    "social_item", "social_item_count", "social_item_state", "social_poll", "presence_places",
})


@dataclass(frozen=True, slots=True)
class Clearance:
    """What given readers may be shown. Only this module makes one."""

    #: References of the place itself; for oneself, of each of one's private chats.
    here: frozenset[str]
    #: References of every room whose people all of the readers are among, `here` included.
    rooms: frozenset[str]
    #: Whether what was given to the whole unit is open: everybody is known and in the unit.
    unit: bool
    #: Whose whereabouts may be told, each set in one place: what is about two people needs one
    #: that holds both. None is anybody's, when nobody is shown it.
    located: tuple[frozenset[str], ...] | None = ()
    #: References of every private chat of the unit, whoever holds it.
    private: frozenset[str] = frozenset()
    #: Whose play may be thought about; None sets no limit beyond `unit`.
    players: frozenset[str] | None = None
    #: The one reader, whose own whereabouts and play are always its own to hear.
    oneself: str | None = None
    aliases: Mapping[str, str] = field(default_factory=dict, repr=False)

    def _person(self, person: str) -> str:
        return self.aliases.get(person, person)

    def locates(self, people: Iterable[str]) -> bool:
        """Whether these readers may be told where `people` are or were."""
        about = {self._person(person) for person in people} - {self.oneself}
        return self.located is None or not about or any(about <= told for told in self.located)

    def permits(
        self, raw: Any, *, origin: str | None, source: str, pointer: bool = False,
    ) -> bool:
        """Whether the readers may know every source of a record: `raw` is its lineage as it is
        stored, `origin` the room it was written in and `source` its table."""
        lineage = Lineage.from_json(raw, origin=origin)
        entries = tuple(lineage.entries())
        if not isinstance(raw, list | tuple | dict | None) or any(
                not held for _, held in lineage.sections):
            entries += (unresolved(origin),)
        if pointer and not entries:  # It says only whom or what it names.
            return origin in self.rooms or not (
                origin is not None
                and (origin in self.private or split_room(origin)[0] == PORTAL))
        rooms = {room for room in (origin, *(e.origin for e in entries)) if room is not None}
        if not rooms <= self.rooms:
            return False
        located = {e.subject for e in entries if e.kind == PRESENCE}
        if None in located or (located and not self.locates(p for p in located if p)):
            return False
        if not rooms and not entries:
            # A link is read with both its ends.
            return source == "edge" or (self.unit and (
                (self.located is None and source not in ("messages", "graph_exchange"))
                or source in _GIVEN_TO_THE_UNIT))
        return all(self._entry(entry, origin) for entry in entries)

    def _entry(self, entry: LineageEntry, origin: str | None) -> bool:
        if entry.kind == PRESENCE:
            return True  # asked of all of them together
        if entry.kind == PLAY:
            return entry.subject is not None and (
                self._person(entry.subject) == self.oneself
                or (self.unit and (self.players is None or entry.subject in self.players)))
        if entry.kind == SOCIAL:
            return self.unit and entry.subject is not None
        if entry.kind in (MESSAGE, FACE) and entry.origin is not None:
            return True
        if entry.kind in (FACE, PERCEPTION) and entry.reads:
            return True  # what it reads is asked in its place
        # What cannot be placed stays in the room it is from. It may be from a private chat, so it
        # is no part of what Nora thinks over for the whole unit.
        return (entry.origin or (origin if self.located is not None else None)) in self.here


def _known(room: RoomFacts, target: RenderRoom) -> frozenset[str]:
    """The people of `room` whom Nora knows. Somebody unknown there takes nothing from them."""
    people = room.present if room.persons is None and room.unnamed else room.persons
    return frozenset(target.canonical(person) for person in people or ())


def _groups(target: RenderRoom, unit: str, private: frozenset[str]) -> tuple[RoomFacts, ...]:
    return tuple(room for room in target.rooms if room.unit == unit
                 and room.platform != PORTAL and not room.references & private)


def _located(target: RenderRoom, people: frozenset[str]) -> frozenset[str]:
    """Who shares it in a group: those of its `people` who do, and who does with all of them."""
    told: frozenset[str] = frozenset()
    for circle in target.circles:
        sharing = frozenset(target.canonical(person) for person in circle)
        told |= sharing if people <= sharing else sharing & people
    return told


def for_room(target: RenderRoom, private: frozenset[str] = frozenset()) -> Clearance:
    """For everybody who may look at one room or is in it now. With somebody unknown, or a list
    that could not be read, only the room itself is open."""
    here, live = target.room, target.live
    if here is None:
        return Clearance(frozenset(), frozenset(), unit=False)
    closed = Clearance(here.references, here.references, unit=False, private=private,
                       aliases=target.aliases)
    if here.persons is None or live is None or not live.everybody_known:
        return closed
    readers = _known(here, target) | frozenset(map(target.canonical, live.person_ids))
    groups = [(room, _known(room, target)) for room in _groups(target, here.unit, private)]
    rooms = here.references.union(
        *(room.references for room, people in groups if readers <= people))
    if not readers <= frozenset[str]().union(*(people for _, people in groups)):
        return Clearance(here.references, rooms, unit=False, private=private,
                         aliases=target.aliases)
    return Clearance(here.references, rooms, unit=True, private=private, aliases=target.aliases,
                     located=(_located(target, readers),) if here.location else ())


def for_oneself(
    target: RenderRoom, identity: str, own: frozenset[str], private: frozenset[str],
) -> Clearance:
    """For one identity alone: its private chats `own` and the groups it is in. A guest in one of
    them closes nothing here."""
    unit = target.room.unit if target.room is not None else ""
    mine = [(room, people) for room in _groups(target, unit, private)
            if identity in (people := _known(room, target))]
    told = tuple(_located(target, people) for room, people in mine if room.location)
    return Clearance(own, own.union(*(room.references for room, _ in mine)), unit=bool(mine),
                     located=told, private=private, oneself=identity, aliases=target.aliases)


def for_nobody(
    rooms: frozenset[str], private: frozenset[str], players: frozenset[str] | None = None,
) -> Clearance:
    """For Nora thinking over one unit alone: its groups together, and no private chat."""
    return Clearance(rooms - private, rooms - private, unit=True, located=None, private=private,
                     players=players)
