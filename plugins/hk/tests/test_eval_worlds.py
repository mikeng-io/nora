"""The plugin's clients against core's evaluation worlds: an eval case's world serves the
Observatory and the car-park feeds the plugin reads, and nothing else leaves."""

from __future__ import annotations

from datetime import datetime

from nora_hk.parking.client import ParkingClient
from nora_hk.weather.hko import HkoWeatherProvider

from evals.outside import outside_world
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


async def test_a_storys_weather_is_read_and_down_at_the_tests_own_time(tmp_path):
    (tmp_path / "outside.yaml").write_text("""
- {service: weather, state: down, until: "2030-03-05T09:00:00+08:00"}
- service: weather
  state: ok
  answer:
    min_c: 14
    max_c: 15
    humidity: 88
    warnings: [Generated rain warning]
    condition: Rain at times.
    days: [{date: 2030-03-06, condition: Sunny, max_c: 21, min_c: 15, rain: Low}]
""", encoding="utf-8")
    at = datetime.fromisoformat("2030-03-05T08:30:00+08:00")
    async with outside_world(tmp_path, lambda: at).http.open("sqlite://"):
        assert await HkoWeatherProvider().current() is None
        at = at.replace(hour=12)
        weather = await HkoWeatherProvider().current(forecast=True)
    assert weather is not None
    assert (weather.temperatures, weather.humidity_pct, weather.warnings) == (
        (("Hong Kong Observatory", 14.5),), 88, ("Generated rain warning",))
    assert (weather.as_of, weather.today_forecast, weather.outlook) == (
        "2030-03-05T12:00:00+08:00", "Rain at times.", "min c: 14\nmax c: 15")
    day, = weather.forecast_days
    assert (day.date, day.max_c, day.min_c, day.rain_probability) == ("20300306", 21.0, 15.0, "Low")
