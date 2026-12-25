"""From the Hong Kong 1980 Grid to the latitude and longitude of the world's maps."""

from __future__ import annotations

import math

# The International 1924 ellipsoid, its origin, and the way from its
# latitude and longitude to the world's (Survey and Mapping Office, explanatory notes on datums).
_A, _E2 = 6_378_388.0, 2 / 297 - 1 / 297**2
_LAT, _LNG = math.radians(22 + 18 / 60 + 43.68 / 3600), math.radians(114 + 10 / 60 + 42.80 / 3600)
_EAST, _NORTH = 836_694.05, 819_069.80
_TO_WORLD = -5.5 / 3600, 8.8 / 3600


def from_grid(east: float, north: float) -> tuple[float, float]:
    """The latitude and longitude of a point of the Hong Kong 1980 Grid, within some metres."""
    lat, arc = _LAT, north - _NORTH + _meridian(_LAT)
    while abs(miss := arc - _meridian(lat)) > 1e-4:
        lat += miss / _A
    sin, tan2 = math.sin(lat), math.tan(lat) ** 2
    across = _A / math.sqrt(1 - _E2 * sin**2)
    along = _A * (1 - _E2) / (1 - _E2 * sin**2) ** 1.5
    d, ratio = (east - _EAST) / across, across / along
    lat -= math.tan(lat) * ratio * (d**2 / 2 - d**4 / 24 * (
        9 * ratio * (1 - tan2) - 4 * ratio**2 + 12 * tan2))
    lng = _LNG + (d - d**3 / 6 * (ratio + 2 * tan2)) / math.cos(math.asin(sin))
    return (round(math.degrees(lat) + _TO_WORLD[0], 6), round(math.degrees(lng) + _TO_WORLD[1], 6))


def _meridian(lat: float) -> float:
    """The length of the meridian from the equator."""
    e4 = _E2**2
    return _A * ((1 - _E2 / 4 - 3 * e4 / 64) * lat
                 - 3 / 8 * (_E2 + e4 / 4) * math.sin(2 * lat)
                 + 15 / 256 * e4 * math.sin(4 * lat))
