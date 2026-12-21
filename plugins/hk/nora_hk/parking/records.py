"""Shared parking records keep consumers independent of provider implementations."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True)
class NearbyParking:
    """Expose distance in metres because working coordinates must stay private."""

    place_id: str
    name: str
    address: str
    lat: float
    lng: float
    distance_m: int


@dataclass(frozen=True)
class StreetParking:
    """What `parking_search` renders for on-street metered parking near a point."""

    total: int
    vacant: int
    streets: tuple[str, ...]


@runtime_checkable
class ParkingProvider(Protocol):
    """Live vacancy at a named Hong Kong car park. None means unavailable, distinct from zero
    spaces. strict=True matches the exact name only; otherwise a substring fallback applies.
    Opening status rides opening_status, never status: the tool spreads this under its own ok."""

    async def vacancy(
        self, *, name: str, strict: bool = False,
    ) -> dict[str, Any] | None: ...


@runtime_checkable
class StreetParkingProvider(Protocol):
    """Nearby metered street parking. None means unavailable, distinct from a
    successful empty read."""

    async def near(
        self, *, lat: float, lng: float, radius_m: float = ...,
    ) -> StreetParking | None: ...
