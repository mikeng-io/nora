"""The clients behind the plugin's tools, built once per process from its settings."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from nora.agent.plugins import PluginContext

from .parking import ParkingClient, StreetParkingClient
from .parking.nearby import NearbyParkingSearch
from .settings import HkSettings
from .transit import TransitClient


@dataclass(frozen=True)
class HkSources:
    transit: Any = None
    weather: Any = None
    parking: Any = None
    street_parking: Any = None
    # Google's nearby search for car parks: present exactly when `[route]` has its key.
    nearby: Any = None


def build(context: PluginContext) -> HkSources:
    settings: HkSettings = context.settings
    weather = None
    # The Observatory needs no key. Disabling weather leaves reads unavailable.
    if settings.weather.enabled:
        from .weather import HkoWeatherProvider

        weather = HkoWeatherProvider(
            url=settings.weather.url,
            lang=settings.weather.lang,
            timeout_seconds=settings.weather.timeout_seconds,
        )
    route = context.config.route
    route_key = context.credentials.get(route.api_key_env, "") if route.enabled else ""
    return HkSources(
        transit=TransitClient(
            kmb_base_url=settings.transit.kmb_base_url,
            mtr_schedule_url=settings.transit.mtr_schedule_url,
            mtr_routes_url=settings.transit.mtr_routes_url,
            mtr_stops_url=settings.transit.mtr_stops_url,
        ),
        weather=weather,
        parking=ParkingClient(index_url=settings.parking.index_url),
        street_parking=StreetParkingClient(
            spaces_url=settings.street_parking.spaces_url,
            occupancy_url=settings.street_parking.occupancy_url,
        ),
        nearby=NearbyParkingSearch(api_key=route_key) if route_key else None,
    )
