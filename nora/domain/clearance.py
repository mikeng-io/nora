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
    unresolved,
)

__all__ = ["Clearance", "for_nobody", "for_oneself", "for_room"]

#: What somebody gave to the whole unit, in rows that name no room.
_GIVEN_TO_THE_UNIT = frozenset({
    "social_item", "social_item_count", "social_item_state", "social_poll",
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
    #: that holds both. Empty is where location is off; None is anybody's, when nobody is shown it.
    located: tuple[frozenset[str], ...] | None = ()
    #: References of every group of the unit: whom or what a record from one only names is no secret
    #: in it. Any other place, a private chat or one not in the unit now, is closed.
    groups: frozenset[str] = frozenset()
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

    @property
    def places(self) -> bool:
        """Whether the places that were saved for the unit may be named."""
        return self.unit or bool(self.located)

    def names(self, origin: str | None) -> bool:
        """Whether these readers may know whom or what a record from `origin` only names."""
        return origin is None or origin in self.rooms or origin in self.groups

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
            return self.names(origin)
        rooms = {room for room in (origin, *(e.origin for e in entries)) if room is not None}
        if not rooms <= self.rooms:
            return False
        located = {e.subject for e in entries if e.kind == PRESENCE}
        if None in located or (located and not self.locates(p for p in located if p)):
            return False
        if not rooms and not entries:
            # A link is read with both its ends.
            return source == "edge" or (source == "presence_places" and self.places) or (
                self.unit and (source in _GIVEN_TO_THE_UNIT or (
                    self.located is None and source not in ("messages", "graph_exchange"))))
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


def _groups(target: RenderRoom, unit: str) -> tuple[RoomFacts, ...]:
    return tuple(room for room in target.rooms if room.unit == unit and room.platform != PORTAL)


def _references(rooms: Iterable[RoomFacts]) -> frozenset[str]:
    return frozenset(reference for room in rooms for reference in room.references)


def _located(
    target: RenderRoom, room: RoomFacts, readers: frozenset[str], *, strangers: bool,
) -> frozenset[str]:
    """Who in a group shares it and, with no strangers there, who shares it with every reader."""
    # Who may look at it without being in it is a reader, and shares nothing there.
    inside = frozenset(map(target.canonical, room.in_room))
    if target.live is not None and room is target.room:
        inside |= frozenset(map(target.canonical, target.live.person_ids))
    told: frozenset[str] = frozenset()
    for circle in target.circles:
        sharing = frozenset(target.canonical(person) for person in circle)
        told |= sharing if readers <= sharing and not strangers else sharing & inside
    return told


def _counted(target: RenderRoom, here: RoomFacts) -> bool:
    """Whether it could be read who is in a room, known to Nora or not."""
    live = target.live
    return (live is not None and live.available and not live.degraded
            and bool(live.person_ids or live.unnamed)
            and (here.persons is not None or here.unnamed or not target.unknown_members))


def for_room(target: RenderRoom) -> Clearance:
    """For everybody who may look at one room or is in it now. Somebody unknown closes the other
    rooms and what is the unit's, and never location, which is the room's own switch."""
    here, live = target.room, target.live
    if here is None:
        return Clearance(frozenset(), frozenset(), unit=False)
    groups = _groups(target, here.unit)
    readers, rooms, unit = _known(here, target), here.references, False
    if live is not None:
        readers |= frozenset(map(target.canonical, live.person_ids))
    if here.persons is not None and live is not None and live.everybody_known:
        held = [(room, _known(room, target)) for room in groups]
        rooms = rooms | _references(room for room, people in held if readers <= people)
        unit = readers <= frozenset[str]().union(*(people for _, people in held))
    located = ((_located(target, here, readers, strangers=not unit),)
               if here.location and readers and _counted(target, here) else ())
    return Clearance(here.references, rooms, unit=unit, located=located,
                     groups=_references(groups), aliases=target.aliases)


def for_oneself(target: RenderRoom, identity: str, own: frozenset[str]) -> Clearance:
    """For one identity alone: its private chats `own` and the groups it is in. Somebody unknown in
    one of them closes nothing here."""
    groups = _groups(target, target.room.unit if target.room is not None else "")
    mine = [(room, people) for room in groups if identity in (people := _known(room, target))]
    told = tuple(_located(target, room, people, strangers=room.unnamed)
                 for room, people in mine if room.location)
    return Clearance(own, own | _references(room for room, _ in mine), unit=bool(mine),
                     located=told, groups=_references(groups if mine else ()), oneself=identity,
                     aliases=target.aliases)


def for_nobody(groups: frozenset[str], players: frozenset[str] | None = None) -> Clearance:
    """For Nora thinking over one unit alone: its groups together, and no private chat."""
    return Clearance(groups, groups, unit=True, located=None, groups=groups, players=players)
