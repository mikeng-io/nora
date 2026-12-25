"""Persist geocodes as a best-effort cache because a storage failure should cost only another
lookup.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.ports import PlaceArea
from nora.domain.presence import haversine_distance_m
from nora.infra.sql.schema import GEOCODE_CACHE

log = logging.getLogger("nora.infra.sql.geocode_cache")

# Use a latitude-adjusted box before exact distance checks because small clusters need few
# candidates.
_M_PER_DEG_LAT = 111_320.0


class SqlGeocodeCacheStore:
    """Satisfies `nora.domain.ports.GeocodeCacheStore`."""

    def __init__(self, engine: AsyncEngine, *, connection: AsyncConnection | None = None) -> None:
        self._engine = engine
        self._connection = connection
        self._held: Sequence[Any] | None = None

    async def held(self) -> SqlGeocodeCacheStore:
        """This cache as it is now, read once, for a round that asks about hundreds of places.
        Its radius reads answer from memory; empty when the read fails, as each of them would be."""
        held = SqlGeocodeCacheStore(self._engine, connection=self._connection)
        try:
            async with self._engine.connect() as conn:
                held._held = (await conn.execute(sa.select(GEOCODE_CACHE))).all()
        except Exception:
            log.exception("geocode_cache read failed; treating as empty")
            held._held = ()
        return held

    async def get(self, *, lat_rounded: float, lng_rounded: float) -> str | None:
        stmt = sa.select(GEOCODE_CACHE.c.address).where(
            GEOCODE_CACHE.c.lat_rounded == lat_rounded,
            GEOCODE_CACHE.c.lng_rounded == lng_rounded,
        )
        try:
            async with self._engine.connect() as conn:
                row = (await conn.execute(stmt)).first()
        except Exception:
            log.exception("geocode_cache read failed; treating as a miss")
            return None
        return None if row is None else str(row.address)

    async def put(
        self, *, lat_rounded: float, lng_rounded: float, address: str,
        area: PlaceArea | None = None,
    ) -> None:
        area = area or PlaceArea()
        stmt = pg_insert(GEOCODE_CACHE).values(
            lat_rounded=lat_rounded, lng_rounded=lng_rounded, address=address,
            district=area.district, city=area.city,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=[GEOCODE_CACHE.c.lat_rounded, GEOCODE_CACHE.c.lng_rounded],
            set_={
                "address": stmt.excluded.address, "district": stmt.excluded.district,
                "city": stmt.excluded.city, "resolved_at": sa.text("now()"),
            },
        )
        try:
            async with self._engine.begin() as conn:
                await conn.execute(stmt)
        except Exception:
            # The caller already has the address and nothing to do differently.
            # Losing the write costs one re-geocode next time this coordinate
            # comes up, never the current answer.
            log.exception("geocode_cache write failed; the address is not cached")

    async def without_area(self, *, limit: int) -> list[tuple[float, float]]:
        """Cached coordinates whose row names no area (written before 0118),
        oldest first: `nora memory backfill-places`' work list. Raises on a
        read failure: a backfill that cannot read must not report «none»."""
        async with self._engine.connect() as conn:
            rows = (await conn.execute(
                sa.select(GEOCODE_CACHE.c.lat_rounded, GEOCODE_CACHE.c.lng_rounded)
                .where(GEOCODE_CACHE.c.district.is_(None), GEOCODE_CACHE.c.city.is_(None))
                .order_by(GEOCODE_CACHE.c.resolved_at, GEOCODE_CACHE.c.lat_rounded,
                          GEOCODE_CACHE.c.lng_rounded)
                .limit(limit)
            )).all()
        return [(float(r.lat_rounded), float(r.lng_rounded)) for r in rows]

    async def set_area(self, *, lat_rounded: float, lng_rounded: float, area: PlaceArea) -> bool:
        """Fill only missing areas. Return False for disappeared or concurrently filled rows so
        retries cannot overwrite updates. Propagate write failures.
        """
        async with self._engine.begin() as conn:
            result = await conn.execute(
                sa.update(GEOCODE_CACHE).where(
                    GEOCODE_CACHE.c.lat_rounded == lat_rounded,
                    GEOCODE_CACHE.c.lng_rounded == lng_rounded,
                    GEOCODE_CACHE.c.district.is_(None), GEOCODE_CACHE.c.city.is_(None),
                ).values(district=area.district, city=area.city)
            )
        return bool(result.rowcount)

    async def nearest_within(
        self, *, lat: float, lng: float, radius_m: float
    ) -> str | None:
        """Find the nearest address within the radius because a cluster centroid rarely matches
        an exact rounded cache key.
        """
        rows = await self._near(lat=lat, lng=lng, radius_m=radius_m)
        return None if not rows else str(rows[0].address)

    async def area_within(
        self, *, lat: float, lng: float, radius_m: float
    ) -> PlaceArea | None:
        """The areas of the nearest cached row within `radius_m` that has
        any, or None: `nora.analytics.units` places an outing by them."""
        for row in await self._near(lat=lat, lng=lng, radius_m=radius_m):
            area = PlaceArea(district=row.district, city=row.city)
            if area:
                return area
        return None

    async def _near(self, *, lat: float, lng: float, radius_m: float) -> list[Any]:
        """Rows within `radius_m`, nearest first; empty on a read failure."""
        if self._held is not None:
            return _nearest(self._held, lat=lat, lng=lng, radius_m=radius_m)
        dlat = radius_m / _M_PER_DEG_LAT
        cos_lat = math.cos(math.radians(lat)) or 1e-9
        dlng = radius_m / (_M_PER_DEG_LAT * cos_lat)
        stmt = sa.select(
            GEOCODE_CACHE.c.lat_rounded, GEOCODE_CACHE.c.lng_rounded, GEOCODE_CACHE.c.address,
            GEOCODE_CACHE.c.district, GEOCODE_CACHE.c.city,
        ).where(
            GEOCODE_CACHE.c.lat_rounded.between(lat - dlat, lat + dlat),
            GEOCODE_CACHE.c.lng_rounded.between(lng - dlng, lng + dlng),
        )
        try:
            if self._connection is not None:
                rows = (await self._connection.execute(stmt)).all()
            else:
                async with self._engine.connect() as conn:
                    rows = (await conn.execute(stmt)).all()
        except Exception as exc:
            if self._connection is None:
                log.exception("geocode_cache radius read failed; treating as a miss")
            else:
                log.warning("held geocode_cache radius read failed (%s)", type(exc).__name__)
            return []
        return _nearest(rows, lat=lat, lng=lng, radius_m=radius_m)


def _nearest(rows: Sequence[Any], *, lat: float, lng: float, radius_m: float) -> list[Any]:
    near = [
        (haversine_distance_m(lat, lng, r.lat_rounded, r.lng_rounded), i, r)
        for i, r in enumerate(rows)
    ]
    return [r for d, _, r in sorted(near, key=lambda t: (t[0], t[1])) if d <= radius_m]
