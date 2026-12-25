"""Separate failed reads from reported sharing_off or no_fix because a failure says nothing
about the member's choice. Keep the member's fix time distinct from the database write time
because a stationary phone can repeat a position.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol, runtime_checkable

_EARTH_RADIUS_M = 6_371_000.0


def haversine_distance_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Return great-circle distance in metres using one formula for all callers."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * _EARTH_RADIUS_M * math.asin(math.sqrt(a))


class WireState(StrEnum):
    """Preserve wire strings through storage and metric labels without enum prefixes."""

    # The phone reported a fresh position and is sharing it.
    LIVE = "live"
    # Sharing, but the last position is old — the phone is backgrounded or still.
    STALE = "stale"
    # The member has location sharing turned OFF. A KNOWN state, not a gap.
    SHARING_OFF = "sharing_off"
    # The phone is unreachable (offline, no signal) — Life360 says so.
    DISCONNECTED = "disconnected"
    # Sharing is on but there is no position at all yet (never located).
    NO_FIX = "no_fix"
    # The DAEMON could not read this member — a read-level failure, never the
    # member's own condition. Held apart from the five above on purpose.
    UNAVAILABLE = "unavailable"


class Ground(Protocol):
    """A saved place's middle, and how far around it still is the place."""

    @property
    def lat(self) -> float: ...
    @property
    def lng(self) -> float: ...
    @property
    def radius_m(self) -> float | None: ...


def within_place(lat: float, lng: float, place: Ground) -> bool:
    """Whether a position is at a place: inside its radius, and never at one without a radius."""
    if place.radius_m is None or place.radius_m <= 0:
        return False
    return haversine_distance_m(lat, lng, place.lat, place.lng) <= place.radius_m


@dataclass(frozen=True)
class SavedPlace:
    """A household-defined landmark with geofence radius in metres. Keep named places distinct
    from inferred stays.
    """

    circle_id: str
    place_id: str
    name: str
    lat: float
    lng: float
    updated_ms: int               # when Nora last saw this place on the wire
    address: str | None = None    # Life360 wire address1/address2, when present
    radius_m: float | None = None


@dataclass(frozen=True)
class PresenceFix:
    """One distinct member fix. Missing fields can reflect device reporting or driving state."""

    circle_id: str
    person_id: str
    ts: int                       # epoch MILLISECONDS — the position's own age
    lat: float
    lng: float
    wire_state: WireState
    recorded_at: int              # epoch MILLISECONDS — when Nora wrote the row
    accuracy_m: float | None = None
    is_driving: bool | None = None
    battery: float | None = None
    address: str | None = None
    # Life360's -1 "unknown" is already None here, so a value is a real speed.
    speed_kmh: float | None = None
    # When Life360 says the member came to this position's place.
    arrived_ms: int | None = None


def recent_fix(fix: PresenceFix, as_of_ms: int) -> bool:
    """Whether the position is within the reflection's six-hour window."""
    return 0 <= as_of_ms - fix.ts <= 6 * 60 * 60 * 1000


@dataclass(frozen=True, slots=True)
class PositionTarget:
    """One person to read current presence for: canonical id, identity family, shared circles
    and the units of rooms that admit them."""

    person_id: str
    identity_ids: tuple[str, ...]
    circles: frozenset[str]
    units: frozenset[str]


@dataclass(frozen=True, slots=True)
class MemberPositionData:
    """Newest collector member state and newest admitted fix per shared circle."""

    states: Mapping[str, WireState]
    fixes: Mapping[str, PresenceFix]


@runtime_checkable
class PresencePositionsStore(Protocol):
    async def read_positions(
        self, targets: Sequence[PositionTarget],
    ) -> dict[str, MemberPositionData]:
        """Return each target's newest state and admitted fix per shared circle."""
        ...
