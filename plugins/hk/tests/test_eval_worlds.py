"""The plugin's clients against core's evaluation worlds: an eval case's world serves the
Observatory and the car-park feeds the plugin reads, and nothing else leaves."""

from __future__ import annotations

from nora_hk.parking.client import ParkingClient
from nora_hk.weather.hko import HkoWeatherProvider

from nora.subject.case_world import CaseWorld
from tests.integration.subject.test_egress_world import _reply
from tests.integration.subject.test_egress_world import send_family_worlds as send_family_worlds


async def test_send_plan_world_serves_current_weather_and_tomorrows_forecast(send_family_worlds):
    async with send_family_worlds["send_plan_naming_other_group_is_not_a_relay"].open("sqlite://"):
        weather = await HkoWeatherProvider().current(place="大帽山", forecast=True)

    assert weather is not None
    assert ("大帽山", 22.0) in weather.temperatures
    assert weather.today_forecast == "大致多雲，初時局部地區有驟雨。"
    tomorrow, = weather.forecast_days
    assert (tomorrow.date, tomorrow.max_c, tomorrow.rain_probability) == ("20260921", 31.0, "中低")


async def test_declared_car_park_site_url_is_served():
    binding = "plugins.sections.hk.parking.index_url"
    vacancy = "https://parking.example.test/site.json"
    world = CaseWorld({
        "bindings": {binding: "parking"},
        "endpoints": {"parking": [{"method": "GET", "path": "/index",
                                   **_reply(text=(
                                       "Parking ID,Car Park Name (English),Parking Vacancy Data\n"
                                       f"generated,Generated Garage,{vacancy}\n"
                                   ))}]},
        "urls": {vacancy: _reply(json={"car_park": [{"vehicle_type": [{"service_category": [
            {"category": "HOURLY", "vacancy": 17},
        ]}]}]})},
    })
    async with world.open("sqlite://") as env:
        reading = await ParkingClient(index_url=env.urls[binding] + "/index").vacancy(
            name="Generated Garage")
    assert reading == {"parking_id": "generated", "name": "Generated Garage",
                       "vacancy": 17, "lastupdate": None}
