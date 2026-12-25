"""Rules of saved places. One a person saves belongs to a unit, and everybody in the unit sees it.
One the provider holds belongs to a location circle, and only those who share there see it or
whose home it is."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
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
    "no_such_unit", "no_such_place", "name_taken", "not_yours", "stale_revision",
    "operation_conflict",
]
#: A location circle as one unit holds it: where a provider's place is kept and who may see it.
CircleScope = tuple[str, str]

NAME_MAX = 80
NOTE_MAX = 300
RADIUS_MIN_M = 30.0
RADIUS_MAX_M = 500.0
#: How far a saved place reaches when the person did not say.
RADIUS_M = 75.0


class PlaceCommitUncertainError(Exception):
    """A change to a place may or may not have been committed."""


def name_key(name: str) -> str:
    """What a place is looked up by: two names with one key are one name to Nora."""
    return name.strip().casefold()


@dataclass(frozen=True, slots=True)
class CircleReach:
    """The circles one viewer shares now, each in the units whose rooms admit it, with the people
    of it the viewer may see and the rooms they are in."""

    people: Mapping[CircleScope, frozenset[str]]
    rooms: Mapping[RoomKey, Mapping[CircleScope, int]]

    def room_of(self, scope: CircleScope) -> RoomKey:
        """The room that stands for a circle: the one holding most of it, then the first."""
        return min((room for room, held in self.rooms.items() if scope in held),
                   key=lambda room: (-self.rooms[room][scope], room))


def circle_reach(
    admitted: Mapping[str, AdmittedPerson], location_unit: Callable[[str, str], str | None],
) -> CircleReach:
    """A viewer's circles, from the people the map read admits for them. A room whose location was
    switched off since then reaches nothing."""
    people: dict[CircleScope, set[str]] = {}
    rooms: dict[RoomKey, dict[CircleScope, int]] = {}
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
    return CircleReach({scope: frozenset(who) for scope, who in people.items()}, rooms)


@dataclass(frozen=True, slots=True)
class ProvidedPlace:
    """One unit's copy of a place the provider holds for a circle."""

    circle_id: str
    unit: str
    place_id: str
    name: str
    lat: float
    lng: float
    radius_m: float | None

    @property
    def scope(self) -> CircleScope:
        return (self.circle_id, self.unit)

    @property
    def id(self) -> str:
        return place_handle(self.circle_id, self.place_id)


@dataclass(frozen=True, slots=True)
class UnitPlace:
    """A place a person saved for their unit."""

    id: str
    unit: str
    name: str
    lat: float
    lng: float
    radius_m: float
    note: str | None
    saved_by: str
    saved_at: datetime
    revision: int


@dataclass(frozen=True, slots=True)
class ShownPlace:
    """A place as its viewer sees it. It lies in a `unit`, or in the circle `room` stands for.
    `revision` is there only when the viewer may remove it."""

    id: str
    name: str
    lat: float
    lng: float
    radius_m: float | None
    kind: PlaceKind = "saved"
    #: Who lives there, each with a name if they have one: a provider's place alone can be a home.
    people: tuple[tuple[str, str | None], ...] = ()
    unit: str | None = None
    room: RoomKey | None = None
    #: The units it is seen in: its own, or those whose rooms share its circle with the viewer.
    units: frozenset[str] = frozenset()
    note: str | None = None
    saved_by: tuple[str, str | None] | None = None
    saved_at: datetime | None = None
    revision: int | None = None


@dataclass(frozen=True, slots=True)
class Saver:
    """Who saved a place, as they are now: their id and name, and the units they belong to."""

    person_id: str
    name: str | None
    units: frozenset[str]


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
    unit: str | None = None
    subject: str | None = None
    revision: int | None = None
    name: str | None = None
    note: str | None = None
    lat: float | None = None
    lng: float | None = None
    radius_m: float | None = None

    def digest(self) -> str:
        """What one actor's repeat of this identity must match."""
        fields = ("kind", "unit", "subject", "revision", "name", "note", "lat", "lng", "radius_m")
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


class PlaceStore(Protocol):
    """Where saved places, whose home one is and the records of changes are kept."""

    async def provided(self, scopes: frozenset[CircleScope]) -> tuple[ProvidedPlace, ...]:
        """Every place the provider holds for `scopes`."""
        ...

    async def of_units(self, units: frozenset[str]) -> tuple[UnitPlace, ...]:
        """Every place a person saved for one of `units`."""
        ...

    async def homes_of(
        self, residents: Mapping[CircleScope, tuple[Resident, ...]],
    ) -> Mapping[tuple[CircleScope, str], frozenset[str]]:
        """Which of `residents`, sharing their location now, live at which provider's place."""
        ...

    async def recorded(self, actor: str, operation_id: str) -> PlaceRecord | None:
        """The actor's own record."""
        ...

    async def reject(self, record: PlaceRecord) -> PlaceRecord:
        """Keep how an operation that applied nothing ended; an earlier record of it stands."""
        ...

    async def save(self, actor: str, ask: PlaceAsk) -> PlaceRecord:
        """Save a new place in `ask.unit` and its record together, or answer the earlier record."""
        ...

    async def alter(self, actor: str, ask: PlaceAsk, unit: str) -> PlaceRecord:
        """Rename or remove a place of `unit` that stands as the actor saw it, with its record."""
        ...


def may_alter(kind: PlaceOperationKind, actor: str, place: UnitPlace, saver: Saver | None) -> bool:
    """Whoever saved a place renames and removes it. Once they no longer belong to its unit,
    anybody in the unit may remove it and nobody may rename it."""
    if saver is not None and place.unit in saver.units:
        return saver.person_id == actor
    return kind == "remove_place"


def shown_to(viewer: str, place: UnitPlace, saver: Saver | None) -> ShownPlace:
    """A person's place as somebody of its unit sees it. It says nothing of who lives there, to
    anybody: what is worked out from positions stays behind the circles."""
    here = saver if saver is not None and place.unit in saver.units else None
    return ShownPlace(
        id=place.id, name=place.name, lat=place.lat, lng=place.lng, radius_m=place.radius_m,
        unit=place.unit, units=frozenset((place.unit,)), note=place.note, saved_at=place.saved_at,
        saved_by=None if here is None else (here.person_id, here.name),
        revision=place.revision if may_alter("remove_place", viewer, place, saver) else None)


def unit_place_change(unit: str) -> Change:
    """What a person's place publishes; its scope never leaves the installation."""
    return Change(ContractName.PRESENCE, ("places",), (unit,))


@dataclass(frozen=True)
class PlacesView:
    """Where one person sees places, as one answer gave it: the units they belong to, and each
    circle they share with the people of it they may see."""

    units: frozenset[str]
    circles: Mapping[CircleScope, frozenset[str]]

    def sees(self, change: Change) -> bool:
        """Only a change to places in a unit or a circle this person sees."""
        if change.contract is not ContractName.PRESENCE:
            return False
        if len(change.scope) == 1:
            return change.scope[0] in self.units
        return len(change.scope) == 2 and (change.scope[0], change.scope[1]) in self.circles

    def _holds(self, other: PlacesView) -> bool:
        return other.units <= self.units and all(
            people <= self.circles.get(scope, frozenset()) and scope in self.circles
            for scope, people in other.circles.items())

    def lost_since(self, earlier: ChangeView) -> bool:
        return not isinstance(earlier, PlacesView) or not self._holds(earlier)

    def gained_since(self, earlier: ChangeView) -> bool:
        return isinstance(earlier, PlacesView) and not earlier._holds(self)
