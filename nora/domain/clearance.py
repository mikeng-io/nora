"""Clearance: who may know what, by docs/design/principles.md, and by nothing else.
It holds no data and opens no store. The readers of an answer are given a `Clearance`; a store
searches within its rooms, and each record that was found is asked about again (`permits`)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from nora.domain.acquaintances import Before, closed_to
from nora.domain.graph_registration import MAY_BE_WORDS
from nora.domain.lineage import (
    ACQUAINTANCE,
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
    message,
    said,
    unresolved,
)

__all__ = ["Clearance", "before_in", "for_nobody", "for_oneself", "for_room", "whose_open"]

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
    #: Whose whereabouts may be told, a set for each open room: what is about two people needs one
    #: that holds both. Empty is where location is off; None is anybody's, when nobody is shown it.
    located: tuple[frozenset[str], ...] | None = ()
    #: Whether somebody of the unit tells in this very place where they are, a guest there or not.
    told_here: bool = False
    #: References of every group of the unit: whom or what a record from one only names is no secret
    #: in it. Any other place, a private chat or one not in the unit now, is closed.
    groups: frozenset[str] = frozenset()
    #: Whose play may be thought about; None sets no limit beyond `unit`.
    players: frozenset[str] | None = None
    #: The one reader, whose own whereabouts and play are always its own to hear.
    oneself: str | None = None
    #: Whether who is in a room, or what a reader may use, could not be read: a room that is closed
    #: may be open, so a refusal says that nobody could look, and never that there is nothing.
    unread: bool = False
    #: As `located`, had everybody there shared it: only where who shares could not be read.
    could_tell: tuple[frozenset[str], ...] | None = None
    #: What was held of one of the readers before they joined, which is closed to them.
    before: Before = field(default_factory=Before)
    aliases: Mapping[str, str] = field(default_factory=dict, repr=False)
    #: Those of `rooms` that are open because anyone may look there: their own words are, and
    #: neither what is the unit's nor where somebody is.
    open_to_anyone: frozenset[str] = frozenset()
    #: References of the unit's groups where the unit lets Nora tell here what is said in them: each
    #: reader is known and in it. Nobody may look there for that, so they are no part of `rooms`.
    told: frozenset[str] = frozenset()

    def for_outside(self, private: frozenset[str] | None = None) -> Clearance:
        """What of this may leave Nora, to a model somebody else runs: nothing from a private chat,
        of which `private` are the references and else those of `here`, nor of where anybody is or
        was, or of what they play. What could not be placed may be from such a chat."""
        return replace(
            self, here=frozenset(), rooms=self.rooms - (self.here if private is None else private),
            located=(), could_tell=None, told_here=False, told=frozenset(), players=frozenset(),
            oneself=None)

    @property
    def location_unread(self) -> bool:
        """Whether nobody could look who tells where they are, or to whom."""
        return self.unread or self.could_tell is not None

    def unsure(
        self, raw: Any, *, origin: str | None, source: str, pointer: bool = False,
        record: str | None = None,
    ) -> bool:
        """Whether a record is closed only because nobody could look who an acquaintance is or who
        tells where they are. One that is closed whatever those say is simply closed."""
        about: dict[str, Any] = {
            "origin": origin, "source": source, "pointer": pointer, "record": record}
        if self.permits(raw, **about):
            return False
        read = replace(self, before=replace(self.before, unread=False, lines_unread=False))
        if self.could_tell is not None:
            read = replace(read, located=self.could_tell,
                           told_here=self.told_here or any(self.could_tell))
        return read.permits(raw, **about)

    def _person(self, person: str) -> str:
        return self.aliases.get(person, person)

    def locates(self, people: Iterable[str]) -> bool:
        """Whether these readers may be told where `people` are or were."""
        about = {self._person(person) for person in people} - {self.oneself}
        return self.located is None or not about or any(about <= told for told in self.located)

    def names(self, origin: str | None) -> bool:
        """Whether these readers may know whom or what a record from `origin` only names."""
        return origin is None or origin in self.rooms or origin in self.groups

    def permits(
        self, raw: Any, *, origin: str | None, source: str, pointer: bool = False,
        record: str | None = None,
    ) -> bool:
        """Whether the readers may know every source of a record: `raw` is its lineage as it is
        stored, `origin` the room it was written in, `source` its table and `record` its id."""
        lineage = Lineage.from_json(raw, origin=origin)
        entries = tuple(lineage.entries())
        if not self.before.permits(
                (e.subject for e in entries if e.kind == ACQUAINTANCE), record, source):
            return False
        entries = tuple(e for e in entries if e.kind != ACQUAINTANCE)
        if not isinstance(raw, list | tuple | dict | None) or any(
                not held for _, held in lineage.sections):
            entries += (unresolved(origin),)
        if pointer and not entries:  # It says only whom or what it names.
            return self.names(origin)
        rooms = {room for room in (origin, *(e.origin for e in entries)) if room is not None}
        if not rooms <= self.rooms:
            return self._tells(entries, origin, source)
        located = [e.subject or "" for e in entries if e.kind == PRESENCE]
        if not all(located) or not self.locates(located):
            return False
        if not rooms and not entries:
            # A link is read with both its ends.
            return source == "edge" or (self.unit and (
                (self.located is None and source not in ("messages", "graph_exchange"))
                or source in _GIVEN_TO_THE_UNIT)) or (
                    source == "presence_places" and self.told_here)
        return all(self._entry(entry, origin) for entry in entries)

    @property
    def tellable(self) -> frozenset[LineageEntry]:
        """Each source that what is told here may have: words of a group of the unit, or anything
        said in this very place."""
        return frozenset((*map(said, self.told | self.here), *map(message, self.here)))

    def _tells(
        self, entries: tuple[LineageEntry, ...], origin: str | None, source: str,
    ) -> bool:
        return bool(self.told and entries) and source in MAY_BE_WORDS and (
            origin is None or origin in self.told | self.here) and self.tellable.issuperset(entries)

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


def people_of(target: RenderRoom, unit: str) -> frozenset[str]:
    """The people of a unit: whom its groups name, and never whoever an open one lets in."""
    return frozenset[str]().union(*(_known(room, target) for room in _groups(target, unit)))


def whose_open(
    target: RenderRoom, clearance: Clearance, unit: str, kind: str,
) -> frozenset[str]:
    """Whose own things of `kind`, such as their play, the readers may be told of in `unit`."""
    # Who asks for themselves alone may be in none of its groups.
    asked = people_of(target, unit) | ({clearance.oneself} - {None})
    return frozenset(person for person in asked if person is not None and clearance.permits(
        [LineageEntry(kind, person).to_json()], origin=None, source=""))


def _open_to(target: RenderRoom, unit: str, readers: frozenset[str]) -> frozenset[str]:
    """The groups of a unit where anyone may look, each of `readers` among them."""
    return _references(
        room for room in _groups(target, unit) if room.anyone is not None
        and readers <= {target.canonical(person) for person in room.anyone})


def _references(rooms: Iterable[RoomFacts]) -> frozenset[str]:
    return frozenset(reference for room in rooms for reference in room.references)


def _across(target: RenderRoom, unit: str, opened: bool) -> frozenset[str]:
    return _references(room for room in _groups(target, unit)
                       if room.tells_across_rooms) if opened else frozenset()


def _told(
    target: RenderRoom, rooms: Iterable[RoomFacts], *, anybody: bool = False,
) -> tuple[frozenset[str], ...]:
    """Who in each of `rooms` with location on shares where they are; `anybody` is all in it."""
    sharing = frozenset(target.canonical(person) for circle in target.circles for person in circle)
    here, live = target.room, target.live
    now = live.person_ids if live is not None and not live.recorded else None
    there = (frozenset(map(
        target.canonical, now if room is here and now is not None else room.in_room))
        for room in rooms if room.location)
    return tuple(there if anybody else (sharing & people for people in there))


def before_in(target: RenderRoom) -> Before:
    """What was held of somebody who may look at one room or is in it now."""
    here, live = target.room, target.live
    if here is None:
        return closed_to(target.links, frozenset())
    told = live is not None and live.available and not live.degraded
    accounts = live.accounts if live is not None and told else None
    # Where anyone may look, or nobody could tell who is there, that is everybody Nora knows.
    people = (None if not told or (here.persons is None and not here.unnamed)
              else _known(here, target))
    if people is not None and live is not None:
        people |= frozenset(map(target.canonical, live.person_ids))
    return closed_to(
        target.links, people, canonical=target.canonical,
        accounts=frozenset((here.platform, account) for account in accounts or ()),
        untold=accounts is None and (
            not told or here.unnamed or (live is not None and live.unnamed > 0)))


def _could_tell(
    target: RenderRoom, rooms: Iterable[RoomFacts],
) -> tuple[frozenset[str], ...] | None:
    return _told(target, rooms, anybody=True) if target.circles_unread else None


def _counted(target: RenderRoom, here: RoomFacts) -> bool:
    """Whether it could be read who is in a room, known to Nora or not."""
    live = target.live
    return (live is not None and live.available and not live.degraded
            and bool(live.person_ids or live.unnamed)
            and (here.persons is not None or here.unnamed or not target.unknown_members))


def for_room(target: RenderRoom) -> Clearance:
    """For everybody who may look at one room or is in it now. Somebody unknown closes the other
    rooms and what is the unit's, and nothing that is from the room itself."""
    here, live = target.room, target.live
    if here is None:
        return Clearance(frozenset(), frozenset(), unit=False)
    groups = _groups(target, here.unit)
    readers, unit, anyone = _known(here, target), False, frozenset[str]()
    open_: tuple[RoomFacts, ...] = (here,)
    if here.persons is not None and live is not None and live.everybody_known:
        readers |= frozenset(map(target.canonical, live.person_ids))
        open_ += tuple(room for room in groups if readers <= _known(room, target)
                       and not room.references & here.references)
        unit = readers <= people_of(target, here.unit)
        anyone = _open_to(target, here.unit, readers)
    tells = open_ if here.location and _counted(target, here) else ()
    located = _told(target, tells)
    told_here = bool(located) and any(
        located[0] & _known(room, target) for room in groups)
    return Clearance(
        here.references, _references(open_) | anyone, unit=unit, groups=_references(groups),
        open_to_anyone=anyone, told=_across(target, here.unit, unit),
        located=located, told_here=told_here, aliases=target.aliases, before=before_in(target),
        could_tell=_could_tell(target, tells),
        unread=target.unknown_members or live is None or not live.available or live.degraded
        or not (live.person_ids or live.unnamed))


def for_oneself(target: RenderRoom, identity: str, own: frozenset[str]) -> Clearance:
    """For one identity alone: its private chats `own` and the groups it is among the people of.
    Somebody unknown in one of them closes nothing here."""
    unit = target.room.unit if target.room is not None else ""
    groups, anyone = _groups(target, unit), _open_to(target, unit, frozenset({identity}))
    mine = tuple(room for room in groups if identity in _known(room, target))
    return Clearance(own, own | _references(mine) | anyone, unit=bool(mine),
                     located=_told(target, mine), open_to_anyone=anyone,
                     told=_across(target, unit, bool(mine)),
                     groups=_references(groups if mine else ()), oneself=identity,
                     unread=target.unknown_members, could_tell=_could_tell(target, mine),
                     aliases=target.aliases,
                     before=closed_to(target.links, frozenset({identity}),
                                      canonical=target.canonical))


def for_nobody(groups: frozenset[str], players: frozenset[str] | None = None) -> Clearance:
    """For Nora thinking over one unit alone: its groups together, and no private chat."""
    return Clearance(groups, groups, unit=True, located=None, groups=groups, players=players)
