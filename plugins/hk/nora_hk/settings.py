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


class HkSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    weather: WeatherSettings = WeatherSettings()
    parking: ParkingSettings = ParkingSettings()
    street_parking: StreetParkingSettings = StreetParkingSettings()


#: Where these settings lived in core, accepted there while the plugin is enabled.
CONFIG_ALIASES = {
    "weather": "weather",
    "street_parking": "street_parking",
    "tool_origins.parking_index_url": "parking.index_url",
}
