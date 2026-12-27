"""Who may know what: the one check of `docs/design/principles.md`.

A record has `Sources`, whoever is present is an `Audience`, and `Audience.may_know` alone answers
whether the one may be used before the other. A feature may refuse more, never allow more.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from nora.domain.lineage import (
    FACE,
    KINDS,
    PERCEPTION,
    PLAY,
    PRESENCE,
    SOCIAL,
    Lineage,
    LineageEntry,
    RenderRoom,
    RoomFacts,
)

__all__ = ["Audience", "Sources", "audience", "nobody_present", "sources"]

#: What a record says about somebody, which that person or a room's settings may limit further.
_ABOUT = frozenset({PRESENCE, SOCIAL, PLAY, FACE})


@dataclass(frozen=True, slots=True)
class Sources:
    """Where a record came from. The default is a record that does not say: nobody may know it."""

    #: Every room it was made from, by its reference.
    rooms: frozenset[str] = frozenset()
    #: Rooms it stays in, because what it was made from there is not known.
    kept_to: frozenset[str] = frozenset()
    #: Every unit that something of it was given to.
    units: frozenset[str] = frozenset()
    #: What it says about whom, (kind, person), as far as a stricter rule decides on that.
    about: frozenset[tuple[str, str]] = frozenset()

    @classmethod
    def given(cls, unit: str) -> Sources:
        """Something somebody gave to a whole unit, a document they shared with it included."""
        return cls(units=frozenset({unit}))

    def __or__(self, other: Sources) -> Sources:
        """What is made from both; a source that is not known leaves the whole unknown."""
        return self.also(other) if self.known and other.known else Sources()

    def also(self, more: Sources) -> Sources:
        """The same record, with more of what it states."""
        return Sources(
            self.rooms | more.rooms,
            self.kept_to | more.kept_to,
            self.units | more.units,
            self.about | more.about,
        )

    @property
    def known(self) -> bool:
        return bool(self.rooms or self.kept_to or self.units)


def _not_asked(_kind: str, _person: str) -> bool:
    return False


@dataclass(frozen=True, slots=True)
class Audience:
    """Who is present, as the rooms whose people they all are among."""

    #: References of the room they are in, and in a private chat of its holder's other ones. When
    #: nobody is present, of every room that is read.
    home: frozenset[str]
    #: References of every room that all of them are among the people of, `home` included.
    rooms: frozenset[str]
    #: The unit, where each of them is known and in it.
    unit: str | None = None
    #: Former id -> the one in use, for whom a record says something about.
    aliases: Mapping[str, str] = field(default_factory=dict)

    def may_know(
        self,
        record: Sources,
        *,
        allowed: Callable[[str, str], bool] = _not_asked,
    ) -> bool:
        """`allowed` answers for what the record says about somebody, by the id in use. Whoever
        does not ask the rule that decides on it is refused."""
        return (
            record.known
            and record.rooms <= self.rooms
            and record.kept_to <= self.home
            and record.units <= {self.unit}
            and all(allowed(kind, self.aliases.get(who, who)) for kind, who in record.about)
        )


def sources(origin: str | None, raw_lineage: Any, *, given_to: str | None = None) -> Sources:
    """A record's sources from what it states: the room it was written in, always, and every room
    it names. What cannot be placed keeps it in the room it was written in, or closes it.
    `given_to` is the unit that a record without a room was given to."""
    if raw_lineage is not None and not isinstance(raw_lineage, list | tuple | Mapping):
        return _unplaced(origin)
    lineage = Lineage.from_json(raw_lineage, origin=origin)
    found = Sources(
        rooms=frozenset() if origin is None else frozenset({origin}),
        units=frozenset() if given_to is None else frozenset({given_to}),
    )
    if any(not entries for _, entries in lineage.sections):
        found = found.also(_unplaced(origin))
    for entry in lineage.entries():
        found = found.also(_named(entry, origin))
    return found


def _named(entry: LineageEntry, origin: str | None) -> Sources:
    """What one entry names; what it reads is asked apart."""
    if entry.kind in _ABOUT and not entry.subject:
        return _unplaced(origin)
    about = frozenset({(entry.kind, entry.subject or "")}) if entry.kind in _ABOUT else frozenset()
    if entry.origin is not None:
        room = frozenset({entry.origin})
        return Sources(room, about=about) if entry.kind in KINDS else Sources(kept_to=room)
    if about or (entry.kind == PERCEPTION and entry.reads):
        return Sources(about=about)
    return _unplaced(origin)


#: No room, no unit and nobody: it closes every record that has it for a source.
_NOWHERE = Sources(kept_to=frozenset({""}))


def _unplaced(origin: str | None) -> Sources:
    return _NOWHERE if origin is None else Sources(kept_to=frozenset({origin}))


def audience(
    target: RenderRoom,
    *,
    direct: frozenset[str],
    own: Iterable[RoomFacts] = (),
) -> Audience:
    """Who is present in `target`, which holds the rooms of every unit, so that a reference that
    names two is known to. `direct` holds every reference of a private chat, and `own` the private
    chats of whoever holds this one, each naming its holder alone."""
    here = target.room
    if here is None:
        return Audience(frozenset(), frozenset())
    own = tuple(own)
    direct = direct.union(*(room.references for room in own))
    every = _distinct((here, *target.rooms, *own))
    here = every[0]
    private = bool(here.references & direct)
    present = _present(target)
    if present is None or (private and len(present) != 1):
        home = _naming([here], every)
        return Audience(home, home, aliases=target.aliases)
    among = [
        room
        for room in every
        if room.unit == here.unit
        and room.persons is not None
        and present <= {target.canonical(p) for p in room.persons}
    ]
    # A private chat is open to nobody but its holder, in their own private chats.
    chats = [room for room in among if room.references & direct and len(room.persons or ()) == 1]
    shared = [room for room in among if not room.references & direct]
    home = _naming([here, *(chats if private else ())], every)
    people = {
        target.canonical(p) for room in every if room.unit == here.unit for p in room.persons or ()
    }
    unit = here.unit if present <= people else None
    return Audience(home, home | _naming(shared, every), unit, target.aliases)


def nobody_present(
    rooms: Iterable[RoomFacts], unit: str, *, direct: frozenset[str], aliases: Mapping[str, str]
) -> Audience:
    """A pass over a unit's rooms together, and over no private chat. One over a private chat is
    read as its holder, present in it alone."""
    every = _distinct(rooms)
    read = _naming(
        [room for room in every if room.unit == unit and not room.references & direct], every
    )
    return Audience(read, read, unit, aliases)


def _distinct(rooms: Iterable[RoomFacts]) -> tuple[RoomFacts, ...]:
    """Each room once, with every id it has: two reads of one may know different former ids."""
    found: list[RoomFacts] = []
    for room in rooms:
        for at, seen in enumerate(found):
            if (seen.platform, seen.unit) == (room.platform, room.unit) and seen.ids & room.ids:
                found[at] = replace(seen, ids=seen.ids | room.ids)
                break
        else:
            found.append(room)
    return tuple(found)


def _present(target: RenderRoom) -> frozenset[str] | None:
    """Whom the room names and who was seen in it; None when one may be somebody unknown."""
    room, live = target.room, target.live
    if room is None or room.persons is None or live is None or not live.everybody_known:
        return None
    return frozenset(target.canonical(p) for p in room.persons | live.person_ids)


def _naming(chosen: Iterable[RoomFacts], every: Iterable[RoomFacts]) -> frozenset[str]:
    """The references of `chosen` that name no other room of `every` too, whatever its unit."""
    named = Counter(ref for room in every for ref in room.references)
    return frozenset(ref for room in chosen for ref in room.references if named[ref] == 1)
