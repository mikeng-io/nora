"""Who somebody may see: the active people on the member list of a room they may view now, and
themselves. Two people who share no such room do not exist for each other."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime

from nora.domain.access_contract import Action, ResourceKind
from nora.domain.managed import (
    AccessQuestion,
    Outcome,
    Verdict,
    complete,
    split_room_scope_id,
    unavailable,
)
from nora.domain.managed_ports import TopologySource
from nora.domain.management import Scope, ScopeKind
from nora.people.app.managed_authority import AuthorityService
from nora.people.app.management_reach import resource_id
from nora.people.app.management_reads import RoomLabel
from nora.people.domain.people_in_reach import KnownPerson, PeopleReads

log = logging.getLogger("nora.people.people_in_reach")

Rooms = Mapping[str, tuple[Scope, ...]]


def _by_name(person: KnownPerson) -> tuple[str, str]:
    return person.name.casefold(), person.id


@dataclass(frozen=True)
class SeenPeople:
    """Everyone `viewer` may see now, and in which room each is listed."""

    viewer: str
    people: Mapping[str, KnownPerson]
    #: (room id, person id), for every room that counts.
    places: frozenset[tuple[str, str]]
    #: Every room the viewer may view, whether or not they are told who is in it, by its name.
    rooms: Mapping[str, str] = field(default_factory=dict)

    def shared_with(self, person_id: str) -> frozenset[str]:
        """The rooms where the viewer sees `person_id`; none for whoever they do not see."""
        return frozenset(room for room, listed in self.places if listed == person_id)

    def others(self) -> tuple[KnownPerson, ...]:
        """Everybody but the viewer, by name."""
        return tuple(sorted(
            (person for person in self.people.values() if person.id != self.viewer), key=_by_name))


@dataclass(frozen=True)
class RoomMembers:
    """A room's active people by name, and when its member list was last seen whole."""

    people: tuple[KnownPerson, ...]
    observed_at: datetime | None


class PeopleInReach:
    """Asks access about every room in one question before the member lists are read, and again
    before anything is released."""

    def __init__(
        self, *, topology: TopologySource, authority: AuthorityService, reads: PeopleReads,
        room_label: RoomLabel,
    ) -> None:
        self._topology = topology
        self._authority = authority
        self._reads = reads
        self._room_label = room_label

    async def _rooms(self, unit: str | None) -> Rooms:
        """Each group room's id, of `unit` alone if given, with every scope of its member list."""
        rooms: dict[str, tuple[Scope, ...]] = {}
        for scope in await self._topology.scopes():
            if scope.kind is not ScopeKind.ROOM:
                continue
            address = await self._topology.address_of(scope)
            if address is None:
                raise ValueError("a listed room has no address")
            if address.kind is not ResourceKind.GROUP_ROOM:
                continue  # a direct room is sealed
            if unit is not None and await self._topology.parent_of(scope) != Scope(
                    ScopeKind.UNIT, unit):
                continue
            room = resource_id(address)
            rooms[room] = (*rooms.get(room, ()), scope)
        return rooms

    async def _viewed(self, viewer: str, rooms: Rooms) -> dict[str, bool]:
        """The rooms `viewer` may view now, each with whether anyone at all may."""
        results = await self._authority.check_many(tuple(
            AccessQuestion(scopes[0], asker, Action.VIEW)
            for scopes in rooms.values() for asker in (viewer, None)))
        if any(result.verdict not in (Verdict.ALLOWED, Verdict.DENIED) for result in results):
            raise ValueError("room access is unavailable")
        return {
            room: results[2 * index + 1].allowed
            for index, room in enumerate(rooms) if results[2 * index].allowed
        }

    async def _read(
        self, viewer: str, only: str | None = None, *, unit: str | None = None,
    ) -> tuple[SeenPeople, Rooms]:
        """Everyone seen, and the rooms that count, whether or not they list anybody."""
        # Every room is asked about even for one, or a failure would tell which rooms exist.
        rooms = await self._rooms(unit)
        asked = {room: rooms[room] for room in await self._viewed(viewer, rooms)
                 if only is None or room == only}
        listed = await self._reads.listed(
            viewer, [scope for scopes in asked.values() for scope in scopes])
        counted: dict[str, tuple[Scope, ...]] = {}
        places: set[tuple[str, str]] = set()
        viewed = await self._viewed(viewer, asked)
        for room, open_to_anyone in viewed.items():
            members = frozenset().union(
                *(listed.lists.get(scope, frozenset()) for scope in asked[room]))
            # Whoever sees a room only because anyone may look has not met its people there.
            if open_to_anyone and viewer not in members:
                continue
            counted[room] = asked[room]
            places |= {(room, person) for person in members}
        seen = {person for _, person in places} | {viewer}
        people = {pid: person for pid, person in listed.people.items() if pid in seen}
        labels = {room: self._room_label(*split_room_scope_id(asked[room][0].id))
                  for room in viewed}
        return SeenPeople(viewer, people, frozenset(places), labels), counted

    async def alone(self, viewer: str) -> SeenPeople | None:
        """`viewer` as they are drawn, without asking access whom they see."""
        try:
            listed = await self._reads.listed(viewer, ())
        except Exception as exc:  # noqa: BLE001 — fail closed without logging people
            log.error("own look unavailable: %s", type(exc).__name__)
            return None
        return SeenPeople(viewer, listed.people, frozenset())

    async def seen_by(self, viewer: str, *, unit: str | None = None) -> SeenPeople | None:
        """Everyone `viewer` may see now, themselves included, and with `unit` only in the rooms
        of that one; None when nobody can tell."""
        try:
            seen, _ = await self._read(viewer, unit=unit)
        except Exception as exc:  # noqa: BLE001 — fail closed without logging people or rooms
            log.error("people in reach unavailable: %s", type(exc).__name__)
            return None
        return seen

    async def in_room(self, viewer: str, room: str) -> tuple[Outcome, RoomMembers | None]:
        """The people of one room `viewer` may view now. Complete with None is nothing found: a
        room they may not view, a direct room and an invented id alike."""
        try:
            seen, counted = await self._read(viewer, room)
            me = seen.people.get(viewer)
            if me is None or me.held:
                return unavailable("caller-changed"), None
            if room not in counted:
                return complete(), None
            observed = await self._reads.list_observed(counted[room])
        except Exception as exc:  # noqa: BLE001 — fail closed without logging people or rooms
            log.error("room members unavailable: %s", type(exc).__name__)
            return unavailable("members-unavailable"), None
        listed = {person for _, person in seen.places}
        members = sorted((p for p in seen.people.values() if p.id in listed), key=_by_name)
        return complete(), RoomMembers(tuple(members), observed)
