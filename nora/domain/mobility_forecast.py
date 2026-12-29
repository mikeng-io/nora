"""Forecast by recency-weighted dwell in each local hour of the week because long stays span
several hours. Compare closed stays against earlier history for anomalies.
"""

from __future__ import annotations

from nora.domain.mobility_habits import (
    HABIT_GAP_MINUTES as HABIT_GAP_MINUTES,
)
from nora.domain.mobility_habits import (
    AnchorEvent as AnchorEvent,
)
from nora.domain.mobility_habits import (
    ArrivalBacktest as ArrivalBacktest,
)
from nora.domain.mobility_habits import (
    Habit as Habit,
)
from nora.domain.mobility_habits import (
    TimeForecast as TimeForecast,
)
from nora.domain.mobility_habits import (
    TripPattern as TripPattern,
)
from nora.domain.mobility_habits import (
    anchor_events as anchor_events,
)
from nora.domain.mobility_habits import (
    backtest_arrivals as backtest_arrivals,
)
from nora.domain.mobility_habits import (
    habits_of as habits_of,
)
from nora.domain.mobility_habits import (
    rollover_minute as rollover_minute,
)
from nora.domain.mobility_habits import (
    time_forecast as time_forecast,
)
from nora.domain.mobility_habits import (
    trip_patterns as trip_patterns,
)
from nora.domain.mobility_habits import (
    window_minute as window_minute,
)
from nora.domain.mobility_place_forecast import (
    ARRIVAL_MIN_MAD_MINUTES as ARRIVAL_MIN_MAD_MINUTES,
)
from nora.domain.mobility_place_forecast import (
    DURATION_MIN_MAD_MS as DURATION_MIN_MAD_MS,
)
from nora.domain.mobility_place_forecast import (
    Anomaly as Anomaly,
)
from nora.domain.mobility_place_forecast import (
    BacktestDay as BacktestDay,
)
from nora.domain.mobility_place_forecast import (
    BacktestResult as BacktestResult,
)
from nora.domain.mobility_place_forecast import (
    Forecast as Forecast,
)
from nora.domain.mobility_place_forecast import (
    PlaceChance as PlaceChance,
)
from nora.domain.mobility_place_forecast import (
    backtest_forecast as backtest_forecast,
)
from nora.domain.mobility_place_forecast import (
    detect_stay_anomalies as detect_stay_anomalies,
)
from nora.domain.mobility_place_forecast import (
    forecast_hour as forecast_hour,
)
from nora.domain.mobility_place_forecast import (
    forecast_window as forecast_window,
)
from nora.domain.mobility_place_forecast import (
    place_words as place_words,
)

__all__ = [
    "ARRIVAL_MIN_MAD_MINUTES",
    "DURATION_MIN_MAD_MS",
    "HABIT_GAP_MINUTES",
    "AnchorEvent",
    "Anomaly",
    "ArrivalBacktest",
    "BacktestDay",
    "BacktestResult",
    "Forecast",
    "Habit",
    "PlaceChance",
    "TimeForecast",
    "TripPattern",
    "anchor_events",
    "backtest_arrivals",
    "backtest_forecast",
    "detect_stay_anomalies",
    "forecast_hour",
    "forecast_window",
    "habits_of",
    "place_words",
    "rollover_minute",
    "time_forecast",
    "trip_patterns",
    "window_minute",
]
