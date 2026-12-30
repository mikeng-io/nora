"""Arrival and departure habit windows, time forecasts, trip patterns, and arrival backtests."""

from __future__ import annotations

import bisect
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import pairwise
from typing import Any, Literal
from zoneinfo import ZoneInfo

from nora.domain.mobility import Stay
from nora.domain.mobility_place_forecast import _WEEK_MS

# Up to 04:00 still belongs to the previous day's evening.
_ROLLOVER_HOUR = 4
# Two event times more than this far apart are different habits.
HABIT_GAP_MINUTES = 90
# How far back a habit is read; routines move with jobs and seasons.
_HABIT_WEEKS = 12
# A departure counts as leaving only when staying away this long (not a short lunch break).
_AWAY_MINUTES = 120
# A closed stay that ended this recently belongs to the same visit as a fresh reading there.
_SAME_VISIT_MS = 30 * 60_000

_BUCKETS = (
    (6, 10, "morning"), (10, 16, "midday"), (16, 21, "evening"),
)


def rollover_minute(ts: int, tz: ZoneInfo) -> tuple[date, int]:
    """The local day an instant belongs to, and its minute of that day, where
    00:00-03:59 counts as the previous day's 24:00-27:59."""
    local = datetime.fromtimestamp(ts / 1000, tz=tz)
    minute = local.hour * 60 + local.minute
    if local.hour < _ROLLOVER_HOUR:
        return local.date() - timedelta(days=1), minute + 1440
    return local.date(), minute


def _window_bounds(from_hour: int, to_hour: int) -> tuple[int, int]:
    """Extend overnight windows past minute 1440 so events after midnight stay ordered."""
    lo, hi = from_hour * 60, to_hour * 60
    if hi <= lo:
        hi += 1440
    return lo, hi


def window_minute(
    ts: int, tz: ZoneInfo, from_hour: int, to_hour: int,
) -> tuple[date, int] | None:
    """Assign instants by the requested window because a fixed day boundary can discard valid
    events.
    """
    lo, hi = _window_bounds(from_hour, to_hour)
    local = datetime.fromtimestamp(ts / 1000, tz=tz)
    minute = local.hour * 60 + local.minute
    for day, m in ((local.date(), minute), (local.date() - timedelta(days=1), minute + 1440)):
        if lo <= m <= hi:
            return day, m
    return None


def _instant_ms(day: date, minute: int, tz: ZoneInfo) -> int:
    """The instant `minute` minutes after `day`'s local midnight."""
    midnight = datetime(day.year, day.month, day.day, tzinfo=tz)
    return int((midnight + timedelta(minutes=minute)).timestamp() * 1000)


@dataclass(frozen=True)
class AnchorEvent:
    kind: Literal["arrival", "departure"]
    ts: int
    day: date
    minute: int


def anchor_events(
    stays: Iterable[Stay], *, place_ids: set[int], tz_name: str,
) -> list[AnchorEvent]:
    """Count transitions to or from other places. Consecutive stays at one place may reflect a
    sampling gap.
    """
    tz = ZoneInfo(tz_name)
    ordered = sorted(stays, key=lambda s: s.started_ts)
    out: list[AnchorEvent] = []
    for prev, cur in pairwise(ordered):
        prev_in, cur_in = prev.place_id in place_ids, cur.place_id in place_ids
        if cur_in and not prev_in:
            day, minute = rollover_minute(cur.started_ts, tz)
            out.append(AnchorEvent("arrival", cur.started_ts, day, minute))
        elif prev_in and not cur_in:
            day, minute = rollover_minute(prev.ended_ts, tz)
            out.append(AnchorEvent("departure", prev.ended_ts, day, minute))
    return out


@dataclass(frozen=True)
class Habit:
    """One kind of day: event times ran from `earliest` to `latest` (rollover minutes) on `days`
    of the days read.
    """

    earliest: int
    latest: int
    days: int


def habits_of(minutes: Iterable[int], *, gap: int = HABIT_GAP_MINUTES) -> tuple[Habit, ...]:
    """Event minutes split into habits wherever two sorted times are more than
    `gap` apart; most frequent first."""
    ordered = sorted(minutes)
    if not ordered:
        return ()
    groups: list[list[int]] = [[ordered[0]]]
    for m in ordered[1:]:
        # Separate habits because one median can misrepresent both early and late returns.
        if m - groups[-1][-1] > gap:
            groups.append([])
        groups[-1].append(m)
    return tuple(sorted(
        (Habit(g[0], g[-1], len(g)) for g in groups),
        key=lambda h: (-h.days, h.earliest),
    ))


@dataclass(frozen=True)
class TimeForecast:
    """Show the total eligible days alongside observed events so readers can see how often the
    habit occurs.
    """

    status: Literal["ok", "insufficient"]
    kind: Literal["arrival", "departure"]
    habits: tuple[Habit, ...]
    days: int
    basis: Literal["weekday", "day_type", "all_days", "none"]
    # unknown: no fresh reading of where they are, so today is not said.
    today: Literal[
        "done", "pending", "stepped_out", "absent", "unknown", "not_today",
    ] = "not_today"
    done_minute: int | None = None
    like_today: tuple[Habit, ...] = ()
    like_today_days: int = 0
    like_today_without: int = 0


def _day_events(
    stays: list[Stay], *, place_ids: set[int], kind: str, tz: ZoneInfo,
    from_hour: int, to_hour: int,
) -> dict[date, list[int]]:
    """Include all arrivals but only departures followed by the minimum time away."""
    events = anchor_events(stays, place_ids=place_ids, tz_name=tz.key)
    returns = sorted(e.ts for e in events if e.kind == "arrival")
    out: dict[date, list[int]] = {}
    for ev in events:
        if ev.kind != kind:
            continue
        if kind == "departure":
            i = bisect.bisect_right(returns, ev.ts)
            if i < len(returns) and returns[i] - ev.ts < _AWAY_MINUTES * 60_000:
                continue
        hit = window_minute(ev.ts, tz, from_hour, to_hour)
        if hit is not None:
            out.setdefault(hit[0], []).append(hit[1])
    return out


def _observed_days(
    stays: list[Stay], *, tz: ZoneInfo, from_hour: int, to_hour: int,
) -> set[date]:
    """The window days on which any stay of theirs overlaps the window."""
    lo, hi = _window_bounds(from_hour, to_hour)
    out: set[date] = set()
    for s in stays:
        first = datetime.fromtimestamp(s.started_ts / 1000, tz=tz).date() - timedelta(days=1)
        last = datetime.fromtimestamp(s.ended_ts / 1000, tz=tz).date()
        d = first
        while d <= last:
            if s.started_ts <= _instant_ms(d, hi, tz) and s.ended_ts >= _instant_ms(d, lo, tz):
                out.add(d)
            d += timedelta(days=1)
    return out


def _at_place(stays: list[Stay], place_ids: set[int], ts: int) -> bool:
    """Require a covering stay because travel cannot establish presence."""
    return any(
        s.started_ts <= ts <= s.ended_ts for s in stays if s.place_id in place_ids
    )


def _today_status(
    forecast: TimeForecast,
    *,
    stays: list[Stay],
    history: list[Stay],
    place_ids: set[int],
    kind: Literal["arrival", "departure"],
    day: date,
    from_hour: int,
    to_hour: int,
    lo: int,
    tz: ZoneInfo,
    now_ms: int,
    at_place_now: bool | None,
    basis_days: list[date],
    events: dict[date, list[int]],
    pick: Any,
) -> TimeForecast:
    """Attach today's observed state and matched-day continuation habits to a base forecast."""
    now_hit = window_minute(now_ms, tz, from_hour, to_hour)
    if now_hit is None or now_hit[0] != day:
        return forecast
    now_minute = now_hit[1]
    if at_place_now is None:
        return TimeForecast(
            "ok", kind, forecast.habits, forecast.days, forecast.basis, today="unknown",
        )
    window_start = _instant_ms(day, lo, tz)
    closed = sorted((s for s in stays if s.ended_ts <= now_ms), key=lambda s: s.started_ts)

    if kind == "arrival" and at_place_now:
        run: list[Stay] = []
        for s in reversed(closed):
            if s.place_id not in place_ids:
                break
            run.insert(0, s)
        since = None
        if (
            run and now_ms - run[-1].ended_ts <= _SAME_VISIT_MS
            and run[0].started_ts >= window_start
        ):
            hit = window_minute(run[0].started_ts, tz, from_hour, to_hour)
            since = hit[1] if hit is not None and hit[0] == day else None
        return TimeForecast(
            "ok", kind, forecast.habits, forecast.days, forecast.basis, today="done",
            done_minute=since,
        )
    if kind == "departure" and not at_place_now:
        left = [
            s.ended_ts for s in closed
            if s.place_id in place_ids and window_start <= s.ended_ts <= now_ms
        ]
        if not left:
            return TimeForecast(
                "ok", kind, forecast.habits, forecast.days, forecast.basis, today="absent",
            )
        hit = window_minute(max(left), tz, from_hour, to_hour)
        # Count a leaving only after two hours away; shorter outings stay `stepped_out`.
        return TimeForecast(
            "ok", kind, forecast.habits, forecast.days, forecast.basis,
            today="done" if now_ms - max(left) >= _AWAY_MINUTES * 60_000 else "stepped_out",
            done_minute=hit[1] if hit is not None else None,
        )

    matched = [
        d for d in basis_days
        if _at_place(history, place_ids, _instant_ms(d, now_minute, tz)) == at_place_now
    ]
    after = [
        pick(later) for d in matched
        if (later := [m for m in events.get(d, ()) if m > now_minute])
    ]
    return TimeForecast(
        "ok", kind, forecast.habits, forecast.days, forecast.basis, today="pending",
        like_today=habits_of(after), like_today_days=len(matched),
        like_today_without=len(matched) - len(after),
    )


def time_forecast(
    stays: list[Stay], *, place_ids: set[int], kind: Literal["arrival", "departure"],
    day: date, from_hour: int, to_hour: int, tz_name: str, history_before_ms: int,
    now_ms: int | None = None, at_place_now: bool | None = None,
    min_days: int = 3,
) -> TimeForecast:
    """Match past days at the same minute using live presence. None leaves today unknown. Use
    the final arrival and first two-hour departure to exclude short breaks.
    """
    tz = ZoneInfo(tz_name)
    oldest = history_before_ms - _HABIT_WEEKS * _WEEK_MS
    history = sorted(
        (s for s in stays if oldest <= s.started_ts and s.ended_ts <= history_before_ms),
        key=lambda s: s.started_ts,
    )
    lo, hi = _window_bounds(from_hour, to_hour)

    def past(d: date) -> bool:
        # Only closed windows count as past days; an open overnight window is partial.
        return d < day and _instant_ms(d, hi, tz) <= history_before_ms

    events = {
        d: ms for d, ms in _day_events(
            history, place_ids=place_ids, kind=kind, tz=tz, from_hour=from_hour,
            to_hour=to_hour,
        ).items() if past(d)
    }
    pick = max if kind == "arrival" else min
    per_day = {d: pick(ms) for d, ms in events.items()}
    observed = {
        d for d in _observed_days(history, tz=tz, from_hour=from_hour, to_hour=to_hour)
        if past(d)
    } | set(per_day)

    weekend = day.weekday() >= 5
    chosen: dict[date, int] = {}
    basis: Literal["weekday", "day_type", "all_days", "none"] = "none"
    in_basis: Any = None
    for level, pred in (
        ("weekday", lambda d: d.weekday() == day.weekday()),
        ("day_type", lambda d: (d.weekday() >= 5) == weekend),
        ("all_days", lambda d: True),
    ):
        candidate = {d: m for d, m in per_day.items() if pred(d)}
        if len(candidate) >= min_days:
            chosen, basis, in_basis = candidate, level, pred  # type: ignore[assignment]
            break
    if not chosen:
        return TimeForecast("insufficient", kind, (), 0, "none")
    basis_days = sorted(d for d in observed if in_basis(d))
    forecast = TimeForecast("ok", kind, habits_of(chosen.values()), len(basis_days), basis)
    if now_ms is None:
        return forecast
    return _today_status(
        forecast, stays=stays, history=history, place_ids=place_ids, kind=kind,
        day=day, from_hour=from_hour, to_hour=to_hour, lo=lo, tz=tz, now_ms=now_ms,
        at_place_now=at_place_now, basis_days=basis_days, events=events, pick=pick,
    )


def _bucket(hour: int) -> str:
    return next((name for lo, hi, name in _BUCKETS if lo <= hour < hi), "night")


@dataclass(frozen=True)
class TripPattern:
    """A recurring journey between two places with middle-half observed durations (minutes)."""

    origin_id: int
    destination_id: int
    day_type: Literal["weekday", "weekend"]
    time_of_day: str
    trips: int
    usual_min_minutes: int
    usual_max_minutes: int
    median_minutes: int


def trip_patterns(
    stays: list[Stay], trips: Iterable[Any], *, tz_name: str, min_trips: int = 3,
    link_gap_ms: int = 45 * 60_000,
) -> list[TripPattern]:
    """Infer recurring routes from adjacent stays and report actual trip durations for
    sufficiently frequent patterns.
    """
    tz = ZoneInfo(tz_name)
    ordered = sorted(stays, key=lambda s: s.started_ts)
    starts = [s.started_ts for s in ordered]
    groups: dict[tuple[int, int, str, str], list[float]] = {}
    for trip in trips:
        i = bisect.bisect_right(starts, trip.started_ts) - 1
        j = bisect.bisect_left(starts, trip.ended_ts)
        if i < 0 or j >= len(ordered):
            continue
        before, after = ordered[i], ordered[j]
        if (
            before.place_id is None or after.place_id is None
            or before.place_id == after.place_id
            or trip.started_ts - before.ended_ts > link_gap_ms
            or after.started_ts - trip.ended_ts > link_gap_ms
        ):
            continue
        local = datetime.fromtimestamp(trip.started_ts / 1000, tz=tz)
        key = (
            before.place_id, after.place_id,
            "weekend" if local.weekday() >= 5 else "weekday", _bucket(local.hour),
        )
        groups.setdefault(key, []).append((trip.ended_ts - trip.started_ts) / 60_000)
    out: list[TripPattern] = []
    for (o, d, day_type, tod), durations in groups.items():
        if len(durations) < min_trips:
            continue
        ordered_d = sorted(durations)
        n = len(ordered_d)
        # Nearest rank at the same distance from each end keeps the middle half symmetric.
        q1, q3 = ordered_d[round((n - 1) / 4)], ordered_d[n - 1 - round((n - 1) / 4)]
        out.append(TripPattern(
            o, d, day_type, tod, n, round(q1), round(q3), round(ordered_d[n // 2]),  # type: ignore[arg-type]
        ))
    return sorted(out, key=lambda p: -p.trips)


@dataclass(frozen=True)
class ArrivalBacktest:
    """Report prediction width alongside hit rate because wide windows can conceal poor arrival
    estimates.
    """

    days: int
    hits: int
    baseline_hits: int
    width_minutes: int = 0

    @property
    def accuracy(self) -> float | None:
        return None if not self.days else self.hits / self.days

    @property
    def baseline_accuracy(self) -> float | None:
        return None if not self.days else self.baseline_hits / self.days

    @property
    def mean_width(self) -> float | None:
        return None if not self.days else self.width_minutes / self.days


def backtest_arrivals(
    stays: list[Stay], *, place_ids: set[int], tz_name: str, start_ms: int,
    end_ms: int, from_hour: int = 16, to_hour: int = 4, tolerance_min: int = 15,
    baseline_band_min: int = 30,
) -> ArrivalBacktest:
    """Hold out each window day and compare the predicted and actual final arrival. Give the
    baseline the same prior stays to prevent leakage.
    """
    tz = ZoneInfo(tz_name)
    lo, _ = _window_bounds(from_hour, to_hour)
    actual = {
        d: max(ms) for d, ms in _day_events(
            stays, place_ids=place_ids, kind="arrival", tz=tz, from_hour=from_hour,
            to_hour=to_hour,
        ).items()
        if start_ms <= _instant_ms(d, lo, tz) < end_ms
    }
    days = hits = baseline_hits = width = 0
    for day, minute in sorted(actual.items()):
        opens = _instant_ms(day, lo, tz)
        fc = time_forecast(
            stays, place_ids=place_ids, kind="arrival", day=day, from_hour=from_hour,
            to_hour=to_hour, tz_name=tz_name, history_before_ms=opens,
        )
        if fc.status != "ok":
            continue
        earlier = sorted(
            max(ms) for d, ms in _day_events(
                [s for s in stays if s.ended_ts <= opens], place_ids=place_ids,
                kind="arrival", tz=tz, from_hour=from_hour, to_hour=to_hour,
            ).items()
            if d < day
        )
        days += 1
        width += sum(h.latest - h.earliest + 2 * tolerance_min for h in fc.habits)
        if any(
            h.earliest - tolerance_min <= minute <= h.latest + tolerance_min
            for h in fc.habits
        ):
            hits += 1
        if earlier and abs(minute - earlier[len(earlier) // 2]) <= baseline_band_min:
            baseline_hits += 1
    return ArrivalBacktest(days, hits, baseline_hits, width)
