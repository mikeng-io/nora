"""Resolve coordinates to human-readable places without interrupting collection. None means no
usable address. This egress is the collector's alone, never the model's: the resolved name
reaches Nora, never the coordinate.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import aiohttp

from nora.domain.ports import PlaceArea, join_bilingual

if TYPE_CHECKING:
    from nora.domain.ports import GeocodeCacheStore

log = logging.getLogger("nora.geocode")

GEOCODE_URL = "https://maps.googleapis.com/maps/api/geocode/json"

# Skip embedded Plus Codes because grid references do not make readable addresses.
_PLUS_CODE_IN_ADDRESS = re.compile(r"[A-Z0-9]{4}\+[A-Z0-9]{2,3}", re.IGNORECASE)

# Google's address-component types for the two areas a place lies in, most
# specific first: the neighbourhood (旺角 / Mong Kok) and what holds it (九龍 /
# Kowloon; Hong Kong has no `locality`, so its first-level area stands in).
_DISTRICT_TYPES = ("neighborhood", "sublocality_level_1", "sublocality")
_CITY_TYPES = ("locality", "administrative_area_level_1")


@dataclass(frozen=True)
class Geocoded:
    """One backend's answer in one language: the formatted address and the
    areas its structured address components name (None where it names none)."""

    address: str
    district: str | None = None
    city: str | None = None


def joined(zh: Geocoded | None, en: Geocoded | None) -> tuple[str, PlaceArea] | None:
    """The «中文 / English» address and areas of one coordinate's two answers;
    None when neither language answered."""
    address = join_bilingual(zh.address if zh else None, en.address if en else None)
    if address is None:
        return None
    area = PlaceArea(
        district=_both(zh.district if zh else None, en.district if en else None),
        city=_both(zh.city if zh else None, en.city if en else None),
    )
    return address, area


#: Drop areas without a supplied screen because unchecked names can contain coordinates.
AreaScreen = Callable[[PlaceArea], PlaceArea | None]


def _both(zh: str | None, en: str | None) -> str | None:
    """Require both languages because monolingual labels would split one district into two hubs."""
    return join_bilingual(zh, en) if zh and zh.strip() and en and en.strip() else None


class CachingBilingualGeocoder:
    """Share caching and failure handling across providers. Each backend supplies
    single-language lookup.
    """

    # Round to roughly eleven metres because stationary phones jitter. Bound the cache for
    # moving users.
    _CACHE_PRECISION = 4
    _CACHE_MAX = 512

    def __init__(
        self, *, cache_store: GeocodeCacheStore | None = None,
        area_screen: AreaScreen | None = None,
    ) -> None:
        # (rounded lat, rounded lng) -> address. Only successful lookups are
        # cached; a miss (None) is NOT stored, so a transient geocode outage does
        # not pin a coordinate to "no address" for the life of the process.
        self._cache: dict[tuple[float, float], str] = {}
        # The durable half: survives a restart, where the dict above does not.
        # Optional — `location_read` wires it; without it the cache is in-memory only.
        self._store = cache_store
        self._area_screen = area_screen

    async def address_for(self, *, lat: float, lng: float) -> str | None:
        """Query Chinese and English separately because providers return a single language per
        call.
        """
        key = (round(lat, self._CACHE_PRECISION), round(lng, self._CACHE_PRECISION))
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        if self._store is not None:
            try:
                persisted = await self._store.get(lat_rounded=key[0], lng_rounded=key[1])
            except Exception:
                # The port promises never to raise; a caller must not depend
                # on that — a store outage costs one live re-resolve, same as
                # a cold cache, never a raised exception here.
                log.exception("geocode_cache read failed — resolving live instead")
                persisted = None
            if persisted is not None:
                self._remember(key, persisted)
                return persisted
        both = joined(await self._fetch(lat, lng, "zh"), await self._fetch(lat, lng, "en"))
        if both is None:
            return None
        address, area = both[0], self._screened(both[1])
        self._remember(key, address)
        if self._store is not None:
            try:
                await self._store.put(
                    lat_rounded=key[0], lng_rounded=key[1], address=address, area=area,
                )
            except Exception:
                log.exception("geocode_cache write failed; the address is not cached")
        return address

    async def area_for(self, *, lat: float, lng: float) -> PlaceArea | None:
        """The areas of `lat,lng` alone, asked afresh in both languages (no
        cache read or write): `nora memory backfill-places` places a cached
        geocode written before its areas were kept. NEVER raises."""
        both = joined(await self._fetch(lat, lng, "zh"), await self._fetch(lat, lng, "en"))
        return None if both is None else self._screened(both[1])

    def _screened(self, area: PlaceArea) -> PlaceArea | None:
        """Return None without a screen because unchecked areas cannot enter the cache."""
        if self._area_screen is None or not area:
            return None
        return self._area_screen(area) or None

    def _remember(self, key: tuple[float, float], address: str) -> None:
        if len(self._cache) >= self._CACHE_MAX:
            # Drop the oldest entry (dicts preserve insertion order) so a
            # long-running process's in-memory tier stays bounded.
            del self._cache[next(iter(self._cache))]
        self._cache[key] = address

    async def _fetch(self, lat: float, lng: float, language: str) -> Geocoded | None:
        raise NotImplementedError


class GoogleGeocoder(CachingBilingualGeocoder):
    """Use Google reverse geocoding only when composition supplies credentials."""

    def __init__(
        self, *, api_key: str, url: str = GEOCODE_URL, timeout_seconds: float = 5.0,
        cache_store: GeocodeCacheStore | None = None,
        area_screen: AreaScreen | None = None,
    ) -> None:
        super().__init__(cache_store=cache_store, area_screen=area_screen)
        self._api_key = api_key
        self._url = url
        self._timeout_seconds = timeout_seconds

    async def _fetch(self, lat: float, lng: float, language: str) -> Geocoded | None:
        """Request zh-HK for Chinese and return None on failure so collection continues."""
        # Screen embedded Plus Codes locally because provider result filters can miss them
        # inside premises.
        payload = await self._get({
            "latlng": f"{lat},{lng}",
            "result_type": "street_address|route|premise|establishment",
        }, language)
        result = _first_result(payload)
        if result is None:
            return None
        district, city = _area_of(result)
        return Geocoded(
            str(result.get("formatted_address") or "").strip(), district=district, city=city,
        )

    async def area_of_place(self, place_id: str) -> PlaceArea | None:
        """Resolve bilingual areas using the provider's place id to avoid sending coordinates.
        None means neither lookup established an area.
        """
        if not place_id:
            return None
        answers = []
        for language in ("zh", "en"):
            payload = await self._get({"place_id": place_id}, language)
            results = payload.get("results") if isinstance(payload, dict) else None
            ok = isinstance(payload, dict) and payload.get("status") == "OK"
            first = results[0] if ok and isinstance(results, list) and results else None
            answers.append(_area_of(first) if isinstance(first, dict) else (None, None))
        (zh_d, zh_c), (en_d, en_c) = answers
        area = PlaceArea(district=_both(zh_d, en_d), city=_both(zh_c, en_c))
        return area or None

    async def _get(self, params: dict[str, str], language: str) -> Any:
        """Return a decoded provider response or None when the request fails."""
        params = {
            **params, "key": self._api_key, "language": "zh-HK" if language == "zh" else "en",
        }
        try:
            timeout = aiohttp.ClientTimeout(total=self._timeout_seconds)
            async with (
                aiohttp.ClientSession(timeout=timeout) as session,
                session.get(self._url, params=params) as response,
            ):
                if response.status != 200:
                    # The key rides in the query; never log the URL or params.
                    log.warning("geocode answered %s", response.status)
                    return None
                try:
                    return await response.json(content_type=None)
                except (ValueError, aiohttp.ContentTypeError):
                    log.warning("geocode did not return JSON")
                    return None
        except Exception as exc:  # noqa: BLE001
            # Catch transport and decoding failures because an optional address must not
            # interrupt the collector.
            log.warning("geocode unreachable: %s", exc)
            return None


def _area_of(result: dict[str, Any]) -> tuple[str | None, str | None]:
    """Prefer specific area types and omit a district that merely repeats the city."""
    components = result.get("address_components")
    if not isinstance(components, list):
        return None, None

    def first(types: tuple[str, ...]) -> str | None:
        for wanted in types:
            for c in components:
                if isinstance(c, dict) and wanted in (c.get("types") or ()):
                    name = str(c.get("long_name") or "").strip()
                    if name:
                        return name
        return None

    district, city = first(_DISTRICT_TYPES), first(_CITY_TYPES)
    return (None if district == city else district), city


def _first_result(payload: Any) -> dict[str, Any] | None:
    """Require OK in the body even on HTTP 200. A Plus Code may precede a street address."""
    if not isinstance(payload, dict) or payload.get("status") != "OK":
        return None
    results = payload.get("results")
    if not isinstance(results, list) or not results:
        return None
    for result in results:
        if not isinstance(result, dict):
            continue
        address = str(result.get("formatted_address") or "").strip()
        if address and not _PLUS_CODE_IN_ADDRESS.search(address):
            return result
    return None
