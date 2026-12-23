"""Rules of saved places: where a viewer finds them, whose they are, who may change one."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol

from nora.domain.api import ContractName, operation_digest
from nora.domain.changes import Change, ChangeView
from nora.location.domain.places import place_handle
from nora.location.domain.positions import AdmittedPerson, RoomKey

PlaceKind = Literal["home", "saved"]
PlaceOperationKind = Literal["save_place", "rename_place", "remove_place"]
PlaceOutcome = Literal["complete", "denied", "rejected"]
PlaceReason = Literal[
    "no_such_room", "circle_unclear", "no_such_place", "not_yours", "stale_revision",
    "operation_conflict",
]
#: A location circle as one unit holds it: where a saved place is kept and who may see it.
PlaceScope = tuple[str, str]

NAME_MAX = 80
NOTE_MAX = 300
RADIUS_MIN_M = 30.0
RADIUS_MAX_M = 500.0
#: How far a saved place reaches when the person did not say.
RADIUS_M = 75.0


class PlaceCommitUncertainError(Exception):
    """A change to a place may or may not have been committed."""


@dataclass(frozen=True, slots=True)
class PlaceReach:
    """The circles one viewer shares now, each in the units whose rooms admit it, with the people
    of it the viewer may see and the rooms they are in."""

    viewer: str
    people: Mapping[PlaceScope, frozenset[str]]
    rooms: Mapping[RoomKey, Mapping[PlaceScope, int]]

    @property
    def scopes(self) -> frozenset[PlaceScope]:
        return frozenset(self.people)

    def room_of(self, scope: PlaceScope) -> RoomKey:
        """The room that stands for a circle: the one holding most of it, then the first."""
        return min((room for room, held in self.rooms.items() if scope in held),
                   key=lambda room: (-self.rooms[room][scope], room))

    def circles_of(self, room: RoomKey) -> tuple[PlaceScope, ...]:
        """The circle a room stands for: the one holding most of the room; several when tied."""
        held = self.rooms.get(room, {})
        most = max(held.values(), default=0)
        return tuple(sorted(scope for scope, count in held.items() if count == most))


def place_reach(
    viewer: str, admitted: Mapping[str, AdmittedPerson],
    location_unit: Callable[[str, str], str | None],
) -> PlaceReach:
    """`viewer`'s reach, from the people the map read admits for them. A room whose location was
    switched off since then reaches nothing."""
    people: dict[PlaceScope, set[str]] = {}
    rooms: dict[RoomKey, dict[PlaceScope, int]] = {}
    for person_id, person in admitted.items():
        for room in person.rooms:
            unit = location_unit(*room)
            if not unit:
                continue
            held = rooms.setdefault(room, {})
            for circle in person.circles:
                scope = (circle, unit)
                people.setdefault(scope, set()).add(person_id)
                held[scope] = held.get(scope, 0) + 1
    return PlaceReach(viewer, {scope: frozenset(who) for scope, who in people.items()}, rooms)


@dataclass(frozen=True, slots=True)
class StoredPlace:
    """One unit's copy of a saved place. `saved_by` is nobody for one the provider holds."""

    circle_id: str
    unit: str
    place_id: str
    name: str
    lat: float
    lng: float
    radius_m: float | None
    revision: int
    saved_by: str | None = None
    saved_at: datetime | None = None
    note: str | None = None

    @property
    def scope(self) -> PlaceScope:
        return (self.circle_id, self.unit)

    @property
    def id(self) -> str:
        return place_handle(self.circle_id, self.place_id)


@dataclass(frozen=True, slots=True)
class ShownPlace:
    """A place as its viewer sees it: who lives there, and who saved it. `revision` is there only
    when they may change it."""

    place: StoredPlace
    kind: PlaceKind
    people: tuple[tuple[str, str], ...]
    saved_by: tuple[str, str] | None
    room: RoomKey
    revision: int | None


@dataclass(frozen=True, slots=True)
class Resident:
    """Someone whose learned home may be told: every id their records carry."""

    person_id: str
    identity_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PlaceAsk:
    """One operation as the door read it; each kind names only the fields it uses."""

    id: str
    kind: PlaceOperationKind
    room: str | None = None
    subject: str | None = None
    revision: int | None = None
    name: str | None = None
    note: str | None = None
    lat: float | None = None
    lng: float | None = None
    radius_m: float | None = None

    def digest(self) -> str:
        """What one actor's repeat of this identity must match."""
        fields = ("kind", "room", "subject", "revision", "name", "note", "lat", "lng", "radius_m")
        return operation_digest({
            name: value for name in fields if (value := getattr(self, name)) is not None})


@dataclass(frozen=True, slots=True)
class PlaceRecord:
    """How an operation ended, kept for its actor alone. It names the place and never its words."""

    actor: str
    id: str
    kind: PlaceOperationKind
    digest: str
    outcome: PlaceOutcome
    recorded_at: datetime
    reason: PlaceReason | None = None
    subject: str | None = None
    revision: int | None = None


@dataclass(frozen=True, slots=True)
class PlaceChange:
    """A change to a place someone saved, as the store applies it."""

    actor: str
    ask: PlaceAsk
    digest: str
    #: Every id the actor's records may carry: what a place's `saved_by` is compared with.
    own_ids: frozenset[str]
    #: Where the actor may see places now, with the people of each circle they may see.
    reach: Mapping[PlaceScope, frozenset[str]] = field(default_factory=dict)


class PlaceStore(Protocol):
    """Where saved places, whose home one is and the records of changes are kept."""

    async def places(self, scopes: frozenset[PlaceScope]) -> tuple[StoredPlace, ...]:
        """Every live place of `scopes`."""
        ...

    async def homes_of(
        self, residents: Mapping[PlaceScope, tuple[Resident, ...]],
    ) -> Mapping[tuple[PlaceScope, str], frozenset[str]]:
        """Which of `residents`, sharing their location now, live at which saved place."""
        ...

    async def operation(self, actor: str, operation_id: str) -> PlaceRecord | None:
        """The actor's own record."""
        ...

    async def reject(self, record: PlaceRecord) -> PlaceRecord:
        """Keep how an operation that applied nothing ended; an earlier record of it stands."""
        ...

    async def save(self, change: PlaceChange, scope: PlaceScope) -> PlaceRecord:
        """Save a new place in `scope` and its record together, or answer the earlier record."""
        ...

    async def alter(self, change: PlaceChange) -> PlaceRecord:
        """Rename or remove a place of the actor's within their reach, with its record."""
        ...


def may_alter(
    change: PlaceChange, found: StoredPlace | None,
) -> tuple[PlaceOutcome, PlaceReason | None]:
    """Whether the actor may change the place that was found: only who saved it, as they saw it."""
    if found is None:
        return "rejected", "no_such_place"
    if found.saved_by is None or found.saved_by not in change.own_ids:
        return "denied", "not_yours"
    if found.revision != change.ask.revision:
        return "rejected", "stale_revision"
    return "complete", None


def place_change(circle_id: str, unit: str) -> Change:
    """The change a saved place publishes; its scope never leaves the installation."""
    return Change(ContractName.PRESENCE, ("places",), (circle_id, unit))


@dataclass(frozen=True)
class PlacesView:
    """The circles one person sees places of, as one answer gave them."""

    scopes: frozenset[PlaceScope]

    def sees(self, change: Change) -> bool:
        """Only a change to places in a circle this person sees."""
        return (change.contract is ContractName.PRESENCE and len(change.scope) == 2
                and (change.scope[0], change.scope[1]) in self.scopes)

    def lost_since(self, earlier: ChangeView) -> bool:
        return not isinstance(earlier, PlacesView) or not earlier.scopes <= self.scopes

    def gained_since(self, earlier: ChangeView) -> bool:
        return isinstance(earlier, PlacesView) and not self.scopes <= earlier.scopes
