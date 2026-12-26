"""The plugin Nora loads from the `nora.plugins` entry point `hk`."""

from __future__ import annotations

from pathlib import Path

from nora.agent.plugins import Plugin

from .catalog import TOOLS
from .settings import CONFIG_ALIASES, HkSettings
from .sources import HkSources, build


def _tool_specs(deps, sources):
    from nora.location import wire

    from .tools.parking import _make_parking_read, _make_parking_search
    from .tools.transit import _make_transit_read
    from .tools.weather import _make_weather_read

    return wire.scoped_tool_specs(deps, {
        "transit_read": lambda d: _make_transit_read(d, sources),
        "weather_read": lambda d: _make_weather_read(d, sources),
        "parking_read": lambda d: _make_parking_read(d, sources),
        "parking_search": lambda d: _make_parking_search(d, sources),
    })


def _geocoder(context, cache_store, area_screen):
    """`[presence] geocode_provider = "hkgov"`: absent without the portal's URL or its token."""
    settings = context.settings.geocoder
    token = context.credentials.get(settings.token_env, "")
    if not (token and settings.url):
        return None
    from .geocode import HKGovGeocoder

    return HKGovGeocoder(service_url=settings.url, token=token, lang_zh=settings.lang_zh,
                         lang_en=settings.lang_en, cache_store=cache_store,
                         area_screen=area_screen)


def _place_search(context):
    from .places import HKGovPlaceSearch

    places = context.settings.places
    return HKGovPlaceSearch(
        url=places.url, timeout_seconds=places.timeout_seconds) if places.enabled else None


def _rail_lines():
    from .transit.rail import rail_lines

    return rail_lines()


def _canned():
    from .testing import (
        CannedNearbyParking,
        CannedParkingProvider,
        CannedStreetParkingProvider,
        CannedTransitSource,
        CannedWeatherProvider,
    )

    return HkSources(transit=CannedTransitSource(), weather=CannedWeatherProvider(),
                     parking=CannedParkingProvider(), street_parking=CannedStreetParkingProvider(),
                     nearby=CannedNearbyParking())


PLUGIN = Plugin(
    name="hk",
    settings=HkSettings,
    tools=TOOLS,
    tool_specs=_tool_specs,
    sources=build,
    eval_dir=Path(__file__).with_name("evals"),
    config_aliases=CONFIG_ALIASES,
    geocoders={"hkgov": _geocoder},
    canned_sources=_canned,
    rail_lines=_rail_lines,
    place_search=_place_search,
    # The token rides the query string, the leakiest position, so logs scrub it.
    credential_envs=lambda settings: (settings.geocoder.token_env,),
)
