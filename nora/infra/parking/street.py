"""Join cached metered-space locations with current street occupancy locally to keep the feed
out of model input. Nothing here raises: a failure is None and the parent tool reports
unavailable.
"""

from __future__ import annotations

import csv
import io
import logging
import math

import aiohttp

from ...domain.parking import StreetParking as StreetParking

log = logging.getLogger("nora.parking")

SPACES_URL = "https://resource.data.one.gov.hk/td/psiparkingspaces/spaceinfo/parkingspaces.csv"
OCCUPANCY_URL = "https://resource.data.one.gov.hk/td/psiparkingspaces/occupancystatus/occupancystatus.csv"

TIMEOUT_SECONDS = 8.0

# A street-parking search radius: metered bays cluster along a block, so
# 300 m is «on this street» while 1500 m (the nearby-parking radius) would
# sweep several districts. Mirrors the walkable-lot argument in nearby.py.
STREET_RADIUS_M = 300.0


class StreetParkingClient:
    """Cache the large space table on first use but refresh occupancy for every question because
    availability changes independently.
    """

    def __init__(
        self,
        *,
        spaces_url: str = SPACES_URL,
        occupancy_url: str = OCCUPANCY_URL,
        timeout_seconds: float = TIMEOUT_SECONDS,
    ) -> None:
        self._spaces_url = spaces_url
        self._occupancy_url = occupancy_url
        self._timeout_seconds = timeout_seconds
        # (lat, lng, street_tc, parking_space_id)
        self._spaces: tuple[tuple[float, float, str, str], ...] | None = None

    async def near(
        self, *, lat: float, lng: float, radius_m: float = STREET_RADIUS_M,
    ) -> StreetParking | None:
        """Metered-space counts within `radius_m` of (lat, lng). None = failed."""
        try:
            spaces = await self._load_spaces()
            occupied = await self._occupancy()
        except Exception:
            log.exception("street parking fetch failed")
            return None
        if spaces is None or occupied is None:
            return None
        # Filter by distance; count total and vacant and collect street names.
        near = [
            (s, occupied.get(s[3], ""))
            for s in spaces if _metres(lat, lng, s[0], s[1]) <= radius_m
        ]
        if not near:
            return StreetParking(total=0, vacant=0, streets=())
        streets: list[str] = []
        seen: set[str] = set()
        vacant = sum(1 for _s, occ in near if occ == "V")
        for s, _occ in near:
            st = s[2].strip()
            if st and st not in seen:
                seen.add(st)
                streets.append(st)
        return StreetParking(
            total=len(near), vacant=vacant, streets=tuple(streets[:5]),
        )

    async def _load_spaces(self) -> tuple[tuple[float, float, str, str], ...] | None:
        if self._spaces is not None:
            return self._spaces
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=self._timeout_seconds),
            raise_for_status=True,
        ) as session, session.get(self._spaces_url) as resp:
            text = await resp.text(encoding="utf-8-sig")
        out: list[tuple[float, float, str, str]] = []
        lines = text.splitlines()
        # Skip the date and blank line before parsing because DictReader would otherwise use the
        # date as field names.
        for _idx, line in enumerate(lines):
            if "ParkingSpaceId" in line and "Latitude" in line:
                break
        else:
            return None
        for row in csv.DictReader(lines[_idx:], fieldnames=None):
            try:
                lat = float(row.get("Latitude") or "")
                lng = float(row.get("Longitude") or "")
            except (TypeError, ValueError):
                continue
            out.append((
                lat, lng,
                (row.get("Street_tc") or row.get("Street") or "").strip(),
                (row.get("ParkingSpaceId") or "").strip(),
            ))
        # Leave the cache unset after an empty parse because a schema change can look like zero
        # spaces. Retry on the next request.
        if not out:
            log.warning("street spaces parse yielded zero rows from a real header")
            return None
        self._spaces = tuple(out)
        return self._spaces

    async def _occupancy(self) -> dict[str, str] | None:
        """ParkingSpaceId -> OccupancyStatus, always fresh."""
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=self._timeout_seconds),
            raise_for_status=True,
        ) as session, session.get(self._occupancy_url) as resp:
            text = await resp.text(encoding="utf-8-sig")
        out: dict[str, str] = {}
        for row in csv.DictReader(io.StringIO(text)):
            pid = (row.get("ParkingSpaceId") or "").strip()
            status = (row.get("OccupancyStatus") or "").strip()
            if pid:
                out[pid] = status
        return out or None


def _metres(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    dy = (lat2 - lat1) * 111_320.0
    dx = (lng2 - lng1) * 111_320.0 * math.cos(math.radians(lat1))
    return math.hypot(dx, dy)
