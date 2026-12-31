"""Who is on somebody's map, by their own clearance, and the rules of a current position."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, Protocol

from nora.domain.clearance import Clearance
from nora.domain.presence import (
    Ground,
    MemberPositionData,
    PresenceFix,
    WireState,
    haversine_distance_m,
    within_place,
)

SharingState = Literal["sharing", "not_sharing", "unavailable"]
RoomKey = tuple[str, str]

_SHARING_WITH_FIX = frozenset({WireState.LIVE, WireState.STALE, WireState.DISCONNECTED})
#: A member's states in which they share their location, with or without a position.
SHARING_STATES = _SHARING_WITH_FIX | frozenset({WireState.NO_FIX})


@dataclass(frozen=True, slots=True)
class AdmittedPerson:
    """One person whose whereabouts the viewer may be told, with every circle they share them in
    and the units whose records may tell them."""

    person_id: str
    circles: frozenset[str]
    units: frozenset[str]


@dataclass(frozen=True, slots=True)
class Reach:
    """What of where people are and were one person's own pages may tell, by one read of their
    clearance in each unit and of who shares each circle."""

    viewer: str
    clearances: Mapping[str, Clearance]
    circles: Mapping[str, frozenset[str]]

    @property
    def people(self) -> dict[str, AdmittedPerson]:
        """Everybody who shares where they are and whom a unit lets the viewer locate, themselves
        included."""
        out = {}
        for person in sorted(frozenset[str]().union(*self.circles.values())):
            units = frozenset(unit for unit, clearance in self.clearances.items()
                              if clearance.locates((person,)))
            if units:
                out[person] = AdmittedPerson(person, frozenset(
                    circle for circle, sharing in self.circles.items() if person in sharing), units)
        return out

    @property
    def together(self) -> tuple[frozenset[str], ...]:
        """The largest sets of people of whom it may be told that they were together: one open room
        has heard of them all."""
        sets = {people | {clearance.oneself or ""} for clearance in self.clearances.values()
                for people in (*(clearance.located or ()), frozenset[str]())}
        return tuple(sorted((one for one in sets if not any(one < other for other in sets)),
                            key=sorted))

    def tells(self, people: Collection[str]) -> bool:
        """Whether what is about all of `people` may be told."""
        return any(clearance.locates(people) for clearance in self.clearances.values())


@dataclass(frozen=True, slots=True)
class CurrentPosition:
    """Newest admitted fix for a sharing person, carrying its own timestamp and age."""

    latitude: float
    longitude: float
    accuracy_m: float
    taken_at: datetime
    age_seconds: int
    stale: bool
    driving: bool | None
    #: When the provider says they came to where this is.
    arrived_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class PlaceName:
    """A place in words. Without an id it is only the street Nora looked up."""

    id: str | None
    name: str
    kind: Literal["home", "saved"] | None


@dataclass(frozen=True, slots=True)
class StayingNow:
    """The stay somebody's newest position is in, as the viewer may see it."""

    place: PlaceName | None
    since: datetime
    #: Whether the time right before `since` cannot be told, so that they may have been there.
    longer: bool = False


@dataclass(frozen=True, slots=True)
class PersonPosition:
    """One viewer-visible person's current sharing state and optional admitted position."""

    person_id: str
    name: str | None
    sharing: SharingState
    position: CurrentPosition | None
    staying: StayingNow | None = None
    #: Where they are, by `place_of`.
    place: PlaceName | None = None


class NamedGround(Ground, Protocol):
    """A saved place the viewer may see."""

    @property
    def id(self) -> str: ...
    @property
    def name(self) -> str: ...


def place_of(
    position: CurrentPosition | None, staying: StayingNow | None, places: Iterable[NamedGround],
) -> PlaceName | None:
    """The one rule for which place a position is at: the nearest whose radius holds it, or else
    the one of the stay it is in. Whoever drives is at none."""
    if position is None or position.driving:
        return None
    at = position.latitude, position.longitude
    around = [(haversine_distance_m(*at, p.lat, p.lng), p.id, p) for p in places
              if within_place(*at, p)]
    known = staying.place if staying else None
    if not around:
        return known
    _, _, nearest = min(around, key=lambda found: found[:2])
    if known is not None and known.id == nearest.id:
        return known
    return PlaceName(nearest.id, nearest.name, None)


def resolve_person_position(
    person_id: str,
    name: str | None,
    *,
    circles: frozenset[str],
    data: MemberPositionData | None,
    observed_at: datetime,
    stale_after_ms: int,
) -> PersonPosition:
    """Combine collector member states and newest admitted fixes across a person's
    circles. A `sharing_off` or `unavailable` circle never supplies a fix."""
    states = data.states if data is not None else {}
    fixes = data.fixes if data is not None else {}
    newest: tuple[PresenceFix, float] | None = None
    for circle_id in circles:
        if states.get(circle_id) not in _SHARING_WITH_FIX:
            continue
        fix = fixes.get(circle_id)
        if fix is None or fix.accuracy_m is None:
            continue
        if newest is None or (fix.ts, fix.recorded_at) > (newest[0].ts, newest[0].recorded_at):
            newest = (fix, fix.accuracy_m)
    if newest is not None:
        best_fix, accuracy_m = newest
        now_ms = int(observed_at.timestamp() * 1000)
        age_ms = now_ms - best_fix.ts
        return PersonPosition(
            person_id=person_id,
            name=name,
            sharing="sharing",
            position=CurrentPosition(
                latitude=best_fix.lat,
                longitude=best_fix.lng,
                accuracy_m=accuracy_m,
                taken_at=datetime.fromtimestamp(best_fix.ts / 1000, tz=UTC),
                age_seconds=max(0, age_ms // 1000),
                stale=age_ms > stale_after_ms,
                driving=best_fix.is_driving,
                arrived_at=None if best_fix.arrived_ms is None
                else datetime.fromtimestamp(best_fix.arrived_ms / 1000, tz=UTC),
            ),
        )
    if any(states.get(circle_id) in (None, WireState.UNAVAILABLE) for circle_id in circles):
        return PersonPosition(person_id=person_id, name=name, sharing="unavailable", position=None)
    if any(states.get(circle_id) in SHARING_STATES for circle_id in circles):
        return PersonPosition(person_id=person_id, name=name, sharing="sharing", position=None)
    return PersonPosition(person_id=person_id, name=name, sharing="not_sharing", position=None)
