"""Canned sources for the plugin's tools: always `ok`, complete, fixed answers, for tests and
offline evaluation (the shape of `nora.testing`'s canned backends)."""

from __future__ import annotations

from typing import Any

from .parking.records import NearbyParking, StreetParking
from .weather.records import WeatherObservation


class CannedWeatherProvider:
    """`nora.domain.ports.WeatherProvider` — a fixed HK observation, always `ok`."""

    async def current(
        self, *, place: str | None = None, forecast: bool = False
    ) -> WeatherObservation | None:
        return WeatherObservation(
            as_of="2026-08-10T12:00:00+08:00",
            temperatures=(("Hong Kong Observatory", 30.0),),
            humidity_pct=78,
            warnings=(),
            general_situation="Fine and dry.",
            today_forecast="Sunny periods, isolated showers.",
            outlook="Hot over the next few days.",
            typhoon="",
            forecast_days=(),
        )


class CannedParkingProvider:
    """Echo the requested venue with fixed vacancy because an unrelated result makes the model
    distrust the answer and repeat searches."""

    async def vacancy(self, *, name: str, strict: bool = False) -> dict[str, Any] | None:
        return {
            "parking_id": "tdc10p1",
            "name": name or "Sai Kung Government Offices Carpark",
            "vacancy": 30,
            "lastupdate": "2026-08-31 11:35:34",
            # Use opening_status because spreading status into the result would overwrite the tool's
            # ok verdict.
            "opening_status": "OPEN",
            "address": "Man Nin Street No 24, Sai Kung",
            # carpark_alt asks «泊車貴唔貴» — vacancy alone drove a follow-up
            # web_search for price. Carry the fee so
            # the model has the whole answer in one call.
            "fee": "HK$27/hour (Mon-Thu), HK$40/hour (Fri-Sun & PH)",
        }


class CannedStreetParkingProvider:
    """Include named streets with the summary because an omitted street row looks like an empty
    result."""

    async def near(
        self, *, lat: float, lng: float, radius_m: float | None = None,
    ) -> StreetParking | None:
        return StreetParking(
            total=12, vacant=4,
            streets=("登打士街", "上海街"),
        )


class CannedNearbyParking:
    """A complete, fixed list of car parks near any point."""

    async def nearby_parking(
        self, *, lat: float, lng: float, radius_m: float | None = None,
    ) -> tuple[NearbyParking, ...]:
        # Complete, fixed list — the model accepts it and does not re-search
        # (the self-terminating shape `parking_search` needs).
        return (
            NearbyParking("g1", "Langham Place Car Park",
                          "31 Ashcombe St, Mong Kok", lat, lng, 50),
            NearbyParking("g2", "Olympian City 2 Car Park",
                          "18 Thistle Marlow Rd, Mong Kok", lat, lng, 400),
        )


class CannedTransitSource:
    """The `transit_read` collaborator (`TransitClient.arrivals` shape) — a canned ETA."""

    async def arrivals(self, route: str, near: str = "") -> dict[str, Any]:
        return {"status": "ok", "route": route, "arrivals": ["3 min", "12 min"]}
