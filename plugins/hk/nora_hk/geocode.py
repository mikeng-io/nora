"""Use Hong Kong's Esri-compatible reverse geocoder. Supply the endpoint from deployment because
the portal issues account-specific URLs.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import aiohttp

from nora.infra.geocode import CachingBilingualGeocoder, Geocoded

if TYPE_CHECKING:
    from nora.domain.ports import GeocodeCacheStore
    from nora.infra.geocode import AreaScreen

log = logging.getLogger("nora.geocode")


class HKGovGeocoder(CachingBilingualGeocoder):
    """`lat, lng -> formatted address` against the HK-gov ArcGIS reverse-geocode.

    `service_url` is the full `.../reverseGeocode` operation URL from the portal;
    `token` is the resolved access token (from the environment, never read here).
    """

    def __init__(
        self,
        *,
        service_url: str,
        token: str,
        timeout_seconds: float = 5.0,
        lang_zh: str = "zh",
        lang_en: str = "en",
        cache_store: GeocodeCacheStore | None = None,
        area_screen: AreaScreen | None = None,
    ) -> None:
        super().__init__(cache_store=cache_store, area_screen=area_screen)
        self._service_url = service_url
        self._token = token
        self._timeout_seconds = timeout_seconds
        self._lang = {"zh": lang_zh, "en": lang_en}

    async def _fetch(self, lat: float, lng: float, language: str) -> Geocoded | None:
        """Send longitude first because Esri expects x,y. Failures yield no address."""
        params = {
            "location": f"{lng},{lat}",
            "f": "json",
            "token": self._token,
            "langCode": self._lang.get(language, language),
            "outSR": "4326",
        }
        try:
            timeout = aiohttp.ClientTimeout(total=self._timeout_seconds)
            async with (
                aiohttp.ClientSession(timeout=timeout) as session,
                session.get(self._service_url, params=params) as response,
            ):
                if response.status != 200:
                    # The token rides in the query; never log the URL or params.
                    log.warning("hkgov geocode answered %s", response.status)
                    return None
                try:
                    payload = await response.json(content_type=None)
                except (ValueError, aiohttp.ContentTypeError):
                    log.warning("hkgov geocode did not return JSON")
                    return None
        except Exception as exc:  # noqa: BLE001
            # Broad and never re-raised: this runs inside the collector loop, so
            # any failure is a missing address, not a dropped cycle.
            log.warning("hkgov geocode unreachable: %s", exc)
            return None
        address = _hkgov_address(payload)
        if address is None:
            return None
        district, city = _hkgov_area(payload)
        return Geocoded(address, district=district, city=city)


def _hkgov_address(payload: Any) -> str | None:
    """Check the error field because ArcGIS can return failures with HTTP success."""
    if not isinstance(payload, dict) or payload.get("error"):
        return None
    address = payload.get("address")
    if not isinstance(address, dict):
        return None
    for field in ("LongLabel", "Match_addr", "Address"):
        value = str(address.get(field) or "").strip()
        if value:
            return value
    return None


def _hkgov_area(payload: dict[str, Any]) -> tuple[str | None, str | None]:
    """Omit duplicate district and city labels and leave missing areas unknown."""
    address = payload.get("address") or {}

    def first(*fields: str) -> str | None:
        for f in fields:
            value = str(address.get(f) or "").strip()
            if value:
                return value
        return None

    district, city = first("Neighborhood", "District"), first("City", "Region")
    return (None if district == city else district), city
