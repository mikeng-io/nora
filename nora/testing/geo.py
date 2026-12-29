"""In-memory doubles for geocoding and geocode cache ports."""

from __future__ import annotations

from nora.domain.ports import (
    PlaceArea,
)
from nora.domain.presence import haversine_distance_m
from nora.testing.blobs import FakeBlobStore as FakeBlobStore
from nora.testing.documents import FakeDocumentStore as FakeDocumentStore


class FakeReverseGeocoder:
    """Record every call to distinguish screening from one demand lookup. Keep separate miss and
    outage switches even though both return None without raising."""

    def __init__(self, address: str | None = "Yoho Mall", *, fail: bool = False) -> None:
        self.address = address
        self.fail = fail
        self.calls: list[tuple[float, float]] = []

    async def address_for(self, *, lat: float, lng: float) -> str | None:
        self.calls.append((lat, lng))
        if self.fail:
            return None
        return self.address


class FakeGeocodeCacheStore:
    """Record reads and writes so callers can verify cache behavior independently of the returned
    address."""

    def __init__(self) -> None:
        self._data: dict[tuple[float, float], str] = {}
        self._areas: dict[tuple[float, float], PlaceArea] = {}
        self.gets: list[tuple[float, float]] = []
        self.puts: list[tuple[float, float, str]] = []

    async def get(self, *, lat_rounded: float, lng_rounded: float) -> str | None:
        self.gets.append((lat_rounded, lng_rounded))
        return self._data.get((lat_rounded, lng_rounded))

    async def put(
        self, *, lat_rounded: float, lng_rounded: float, address: str,
        area: PlaceArea | None = None,
    ) -> None:
        self.puts.append((lat_rounded, lng_rounded, address))
        self._data[(lat_rounded, lng_rounded)] = address
        self._areas[(lat_rounded, lng_rounded)] = area or PlaceArea()

    def _near(self, lat: float, lng: float, radius_m: float) -> list[tuple[float, float]]:
        """Keys within `radius_m`, nearest first (ties in insertion order)."""
        found = [
            (haversine_distance_m(lat, lng, k[0], k[1]), i, k)
            for i, k in enumerate(self._data)
        ]
        return [k for d, _, k in sorted(found, key=lambda t: (t[0], t[1])) if d <= radius_m]

    async def nearest_within(self, *, lat: float, lng: float, radius_m: float) -> str | None:
        near = self._near(lat, lng, radius_m)
        return self._data[near[0]] if near else None

    async def area_within(self, *, lat: float, lng: float, radius_m: float) -> PlaceArea | None:
        for key in self._near(lat, lng, radius_m):
            if self._areas[key]:
                return self._areas[key]
        return None

    async def held(self) -> FakeGeocodeCacheStore:
        return self
