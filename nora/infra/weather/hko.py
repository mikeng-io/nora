"""Read territory-wide Hong Kong Observatory data in Traditional Chinese for local station names
and warnings without disclosing coordinates. Return None if current conditions are unavailable.
Forecasts are optional and the nine-day report is fetched only on request.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import aiohttp

from nora.domain.models import DailyForecast, WeatherObservation

log = logging.getLogger("nora.weather")

HKO_OPENDATA_URL = "https://data.weather.gov.hk/weatherAPI/opendata/weather.php"


class HkoWeatherProvider:
    """HK Observatory Open Data → `WeatherObservation`, or None. NEVER raises.

    Constructed once per process and held by the tool registry. Keyless, so it is
    built whenever `[weather] enabled` — there is no key to gate on."""

    def __init__(
        self,
        *,
        url: str = HKO_OPENDATA_URL,
        lang: str = "tc",
        timeout_seconds: float = 8.0,
    ) -> None:
        self._url = url
        self._lang = lang
        self._timeout_seconds = timeout_seconds

    async def current(
        self, *, place: str | None = None, forecast: bool = False,
    ) -> WeatherObservation | None:
        """Keep the place local because the feed covers the territory. None signals a failed
        current reading. Include the nine-day forecast on request.
        """
        try:
            return await self._current(forecast=forecast)
        except Exception:  # keep provider errors out of the turn
            log.exception("weather lookup failed")
            return None

    async def _current(self, *, forecast: bool) -> WeatherObservation | None:
        data_types = ["rhrread", "flw"] + (["fnd"] if forecast else [])
        timeout = aiohttp.ClientTimeout(total=self._timeout_seconds)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            bodies = await asyncio.gather(
                *(self._get(session, dt) for dt in data_types),
                return_exceptions=True,
            )
        got: dict[str, dict[str, Any]] = {}
        for dt, body in zip(data_types, bodies, strict=False):
            if isinstance(body, dict):
                got[dt] = body
            elif isinstance(body, BaseException):
                log.warning("weather %s errored: %s", dt, body)

        rhrread = got.get("rhrread")
        if rhrread is None:
            # The current reading is the load-bearing half — without it there is
            # no answer, only «I couldn't get the weather».
            return None
        temps, humidity, warnings, as_of = _parse_current(rhrread)
        if not temps:
            return None

        flw = got.get("flw") or {}
        forecast_days = _parse_forecast(got.get("fnd")) if forecast else ()

        return WeatherObservation(
            as_of=as_of,
            temperatures=temps,
            humidity_pct=humidity,
            warnings=warnings,
            general_situation=_text(flw.get("generalSituation")),
            today_forecast=_text(flw.get("forecastDesc")),
            outlook=_text(flw.get("outlook")),
            typhoon=_text(flw.get("tcInfo")),
            forecast_days=forecast_days,
        )

    async def _get(self, session: aiohttp.ClientSession, data_type: str) -> dict[str, Any] | None:
        """One HKO dataType as a dict, or None on any non-200 / non-JSON body."""
        params = {"dataType": data_type, "lang": self._lang}
        async with session.get(self._url, params=params) as response:
            if response.status != 200:
                log.warning("weather %s answered %s", data_type, response.status)
                return None
            try:
                payload = await response.json(content_type=None)
            except (ValueError, aiohttp.ContentTypeError):
                log.warning("weather %s did not return JSON", data_type)
                return None
        return payload if isinstance(payload, dict) else None


def _parse_current(
    payload: dict[str, Any],
) -> tuple[tuple[tuple[str, float], ...], int | None, tuple[str, ...], str]:
    """Accept empty warning strings as well as lists because HKO varies the field by state."""
    temps: list[tuple[str, float]] = []
    for item in _data_list(payload.get("temperature")):
        place = str(item.get("place") or "").strip()
        value = item.get("value")
        if place and isinstance(value, (int, float)):
            temps.append((place, float(value)))

    humidity: int | None = None
    for item in _data_list(payload.get("humidity")):
        value = item.get("value")
        if isinstance(value, (int, float)):
            humidity = int(value)
            break

    raw_warn = payload.get("warningMessage")
    warnings: tuple[str, ...]
    if isinstance(raw_warn, str):
        warnings = (raw_warn,) if raw_warn.strip() else ()
    elif isinstance(raw_warn, list):
        warnings = tuple(str(w).strip() for w in raw_warn if str(w).strip())
    else:
        warnings = ()

    temp = payload.get("temperature")
    as_of = str(temp.get("recordTime") or "") if isinstance(temp, dict) else ""
    if not as_of:
        as_of = str(payload.get("updateTime") or "")

    return tuple(temps), humidity, warnings, as_of


def _parse_forecast(payload: dict[str, Any] | None) -> tuple[DailyForecast, ...]:
    """`fnd.weatherForecast` → a tuple of `DailyForecast`, or () if absent."""
    if not isinstance(payload, dict):
        return ()
    days = payload.get("weatherForecast")
    if not isinstance(days, list):
        return ()
    out: list[DailyForecast] = []
    for day in days:
        if not isinstance(day, dict):
            continue
        out.append(DailyForecast(
            date=str(day.get("forecastDate") or ""),
            weekday=_text(day.get("week")),
            weather=_text(day.get("forecastWeather")),
            wind=_text(day.get("forecastWind")),
            max_c=_temp_value(day.get("forecastMaxtemp")),
            min_c=_temp_value(day.get("forecastMintemp")),
            rain_probability=_text(day.get("PSR")),
        ))
    return tuple(out)


def _data_list(section: Any) -> list[dict[str, Any]]:
    """The `data` list inside a `{recordTime, data:[...]}` section, or []."""
    if not isinstance(section, dict):
        return []
    data = section.get("data")
    return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []


def _temp_value(section: Any) -> float | None:
    """The `value` inside a `{value, unit}` temperature object, or None."""
    if isinstance(section, dict) and isinstance(section.get("value"), (int, float)):
        return float(section["value"])
    return None


def _text(value: Any) -> str:
    """A trimmed string, or "" — HKO omits a field by sending "" already."""
    return str(value).strip() if isinstance(value, str) else ""
