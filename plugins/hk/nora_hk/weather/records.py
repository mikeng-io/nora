"""What a weather reading is, and the port a weather source implements."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class DailyForecast:
    """One day of a multi-day forecast — a row of `WeatherObservation.forecast_days`."""

    date: str                  # provider date string, e.g. "20260809"
    weekday: str               # e.g. 「星期日」
    weather: str               # the day's forecast sentence
    wind: str                  # wind description ("" if the provider omits it)
    max_c: float | None
    min_c: float | None
    rain_probability: str      # PSR bucket 「低」/「中」/「高」, or "" if absent


@dataclass(frozen=True)
class WeatherObservation:
    """Include warnings and typhoon signals in every weather answer because current conditions
    alone can conceal danger. Never carries a coordinate.
    """

    as_of: str                                      # provider timestamp, ISO-8601
    temperatures: tuple[tuple[str, float], ...]     # (station/place name, celsius)
    humidity_pct: int | None                        # None if the provider omits it
    warnings: tuple[str, ...]                        # active warnings, verbatim
    general_situation: str                          # the broad synoptic picture
    today_forecast: str                             # today/tonight forecast sentence
    outlook: str                                    # the days-ahead outlook line
    typhoon: str                                    # tropical-cyclone track note, "" if none
    forecast_days: tuple[DailyForecast, ...]        # empty unless forecast requested


@runtime_checkable
class WeatherProvider(Protocol):
    """Current local weather. Return None on failure so missing evidence cannot
    become a weather claim. A provider that sends `place` upstream must screen it for
    identifiers and coordinates at the tool layer first."""

    async def current(
        self, *, place: str | None = None, forecast: bool = False,
    ) -> WeatherObservation | None: ...
