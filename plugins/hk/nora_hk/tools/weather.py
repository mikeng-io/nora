"""`weather_read`: the Hong Kong Observatory's current conditions, warnings and outlook."""

from __future__ import annotations

import logging
from collections.abc import Mapping

from nora.agent.egress import scan_outside
from nora.location.app.circles import record_result as _record

from ..weather.records import WeatherObservation

log = logging.getLogger("nora.tools")

_WEATHER_OFF: Mapping[str, object] = {
    "status": "unavailable",
    "note": "I couldn't reach the weather service just now. Say you couldn't check, "
    "and don't invent a temperature or forecast.",
}


def _weather_result(obs: WeatherObservation) -> dict[str, object]:
    """Render the weather observation for the model."""
    result: dict[str, object] = {
        "status": "ok",
        "as_of": obs.as_of,
        "warnings": list(obs.warnings),  # always present (may be []); lead with it
        "temperatures": [{"place": p, "c": c} for p, c in obs.temperatures],
    }
    # Lead with any active warning because it outranks temperature.
    note = []
    if obs.warnings:
        note.append(
            "Lead with the warnings: a typhoon signal or rainstorm matters "
            "more than the temperature, so never call the weather fine "
            "while one is up."
        )
    if obs.temperatures:
        note.append(
            "temperatures are HKO stations across HK: use the one nearest "
            "the place asked about, and don't read them all out."
        )
    if note:
        result["note"] = " ".join(note)
    if obs.humidity_pct is not None:
        result["humidity_pct"] = obs.humidity_pct
    for key, value in (
        ("general_situation", obs.general_situation),
        ("today", obs.today_forecast),
        ("outlook", obs.outlook),
        ("typhoon", obs.typhoon),
    ):
        if value:
            result[key] = value
    if obs.forecast_days:
        result["forecast"] = [
            {
                "date": d.date,
                "weekday": d.weekday,
                "weather": d.weather,
                "wind": d.wind,
                "max_c": d.max_c,
                "min_c": d.min_c,
                "rain": d.rain_probability,
            }
            for d in obs.forecast_days
        ]
    return result


def _make_weather_read(deps, sources):
    content_checks = deps.content_checks
    metrics = deps.metrics
    weather_source = sources.weather

    async def weather_read(place: str | None = None, forecast: bool = False) -> dict:
        """The weather in Hong Kong: current conditions, any warnings, the outlook.
        Call this for anything about HK weather.

        One call gives temperatures across HK, humidity, any warnings in force and
        today's outlook. Set `forecast=True` when they ask about the days ahead.

        Returns `status`: ok or unavailable, with a `note` on how to report it.

        Args:
            place: the district or place they asked about, in their words (optional).
            forecast: True to add the 9-day forecast; default False.
        """
        if kind := scan_outside(place or "", content_checks=content_checks):
            _record(metrics, "weather_read", "unavailable", reason=kind)
            return {"status": "unavailable", "note": "Give a public district or place name."}
        if weather_source is None:
            _record(metrics, "weather_read", "unavailable")
            return dict(_WEATHER_OFF)
        try:
            obs = await weather_source.current(place=place, forecast=forecast)
        except Exception:  # A tool must not raise into the loop.
            log.exception("weather_read failed")
            obs = None
        if obs is None:
            _record(metrics, "weather_read", "unavailable")
            return dict(_WEATHER_OFF)
        _record(metrics, "weather_read", "ok", forecast=forecast, warned=bool(obs.warnings))
        return _weather_result(obs)

    return weather_read
