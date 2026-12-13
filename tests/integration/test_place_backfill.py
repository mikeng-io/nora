"""The retained geocode backfill on PostgreSQL."""

from __future__ import annotations

from nora.app.place_backfill import backfill_places
from nora.domain.ports import PlaceArea
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.geocode_cache import SqlGeocodeCacheStore
from nora.infra.sql.migrations_runner import run_migrations

_AREA = PlaceArea(district="旺角 / Mong Kok", city="九龍 / Kowloon")


class _Geocoder:
    def __init__(self, area: PlaceArea = _AREA) -> None:
        self.asked: list[tuple[float, float]] = []
        self._area = area

    async def area_for(self, *, lat: float, lng: float) -> PlaceArea | None:
        self.asked.append((lat, lng))
        return self._area


async def test_a_cached_geocodes_area_is_screened_before_it_is_written(clean_pg_url):
    """The R-28 screen a venue's areas pass also stands before the geocode
    cache: an area name that reads as a coordinate is dropped, and the rest
    is written."""
    run_migrations(clean_pg_url)
    engine = create_sql_engine(clean_pg_url)
    cache = SqlGeocodeCacheStore(engine)
    await cache.put(lat_rounded=1.0, lng_rounded=2.0, address="cached")
    done = await backfill_places(
        cache=cache,
        geocoder=_Geocoder(PlaceArea(district=_AREA.district, city="1.5, 2.5")),
        apply=True, per_second=1000.0,
    )
    assert done.geocodes.placed == 1
    assert await cache.area_within(lat=1.0, lng=2.0, radius_m=10.0) == PlaceArea(
        district=_AREA.district,
    )
    await engine.dispose()
