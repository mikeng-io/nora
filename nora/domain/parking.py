"""Shared parking records keep consumers independent of provider implementations."""

from __future__ import annotations

from dataclasses import dataclass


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
