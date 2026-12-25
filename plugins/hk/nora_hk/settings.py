"""`[plugins.hk]`: the plugin's settings. Each part keeps the defaults and limits it had in core,
so an operator's existing sections validate unchanged (see `CONFIG_ALIASES`)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class WeatherSettings(BaseModel):
    """Optional current weather and forecasts for weather_read."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    provider: Literal["hko"] = "hko"
    url: str = "https://data.weather.gov.hk/weatherAPI/opendata/weather.php"
    lang: str = "tc"
    timeout_seconds: float = Field(default=8.0, gt=0)


class TransitSettings(BaseModel):
    """Fixed endpoints for Hong Kong bus arrivals and their catalogues."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kmb_base_url: str = "https://data.etabus.gov.hk"
    mtr_schedule_url: str = "https://rt.data.gov.hk/v1/transport/mtr/bus/getSchedule"
    mtr_routes_url: str = "https://opendata.mtr.com.hk/data/mtr_bus_routes.csv"
    mtr_stops_url: str = "https://opendata.mtr.com.hk/data/mtr_bus_stops.csv"


class ParkingSettings(BaseModel):
    """The car-park list behind live vacancy."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    index_url: str = "https://static.data.gov.hk/td/parking-vacancy/dataspec/car_park_list.csv"


class StreetParkingSettings(BaseModel):
    """Transport Department space and occupancy feeds."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    spaces_url: str = "https://resource.data.one.gov.hk/td/psiparkingspaces/spaceinfo/parkingspaces.csv"
    occupancy_url: str = (
        "https://resource.data.one.gov.hk/td/psiparkingspaces/occupancystatus/occupancystatus.csv"
    )


class GeocoderSettings(BaseModel):
    """The Hong Kong government's reverse geocoder, chosen by `[presence] geocode_provider =
    "hkgov"`. The portal issues each account its own `url`; without it or the token the
    geocoder is absent."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    url: str = ""
    token_env: str = "HKGOV_MAPS_TOKEN"  # noqa: S105 — names an env var, not a secret
    lang_zh: str = "zh"
    lang_en: str = "en"


class PlaceSettings(BaseModel):
    """The government's map search, which finds where a plan takes place by its name and town."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = True
    url: str = "https://www.map.gov.hk/gs/api/v1.0.0/locationSearch"
    timeout_seconds: float = Field(default=10.0, gt=0)


class HkSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    weather: WeatherSettings = WeatherSettings()
    transit: TransitSettings = TransitSettings()
    parking: ParkingSettings = ParkingSettings()
    street_parking: StreetParkingSettings = StreetParkingSettings()
    geocoder: GeocoderSettings = GeocoderSettings()
    places: PlaceSettings = PlaceSettings()


#: Where these settings lived in core, accepted there while the plugin is enabled.
CONFIG_ALIASES = {
    "weather": "weather",
    "transit": "transit",
    "street_parking": "street_parking",
    "tool_origins.parking_index_url": "parking.index_url",
    "presence.hkgov_geocode_url": "geocoder.url",
    "presence.hkgov_token_env": "geocoder.token_env",
    "presence.hkgov_lang_zh": "geocoder.lang_zh",
    "presence.hkgov_lang_en": "geocoder.lang_en",
}
