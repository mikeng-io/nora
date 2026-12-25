"""Which home somebody has left, by where they spend their nights."""

from __future__ import annotations

from collections.abc import Hashable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from typing import TypeVar
from zoneinfo import ZoneInfo

from nora.domain.mobility import LabelResult, Stay

K = TypeVar("K", bound=Hashable)

#: The local hours in which nearly everybody is where they sleep.
NIGHT_HOURS = (1, 5)
#: A night belongs to the place that held most of those hours, so to one at most.
_MOST_OF_A_NIGHT_MS = 2 * 3_600_000 + 1
#: Somebody lives where they spent this many of their last seven nights.
HOME_NIGHTS = 3
RECENT_NIGHTS = 7
#: A home without a night for this long gives way to the one they sleep at.
LEFT_AFTER_NIGHTS = 14


def nights_at(stays: Sequence[Stay], *, now_ms: int, tz_name: str) -> frozenset[int]:
    """How many nights ago each night spent in `stays` was, 0 for the newest one that is over,
    as far back as `LEFT_AFTER_NIGHTS`."""
    tz = ZoneInfo(tz_name)
    here = datetime.fromtimestamp(now_ms / 1000, tz=tz)
    first, last = NIGHT_HOURS
    newest = here.date() - timedelta(days=0 if here.hour >= last else 1)
    oldest = now_ms - (LEFT_AFTER_NIGHTS + 2) * 86_400_000
    recent = [s for s in stays if s.ended_ts > oldest]
    found = set()
    for ago in range(LEFT_AFTER_NIGHTS):
        day = newest - timedelta(days=ago)
        start, end = (
            int(datetime(day.year, day.month, day.day, hour, tzinfo=tz).timestamp() * 1000)
            for hour in (first, last))
        held = sum(max(0, min(s.ended_ts, end) - max(s.started_ts, start)) for s in recent)
        if held >= _MOST_OF_A_NIGHT_MS:
            found.add(ago)
    return frozenset(found)


def without_left_homes(
    labels: Mapping[K, LabelResult], stays: Mapping[K, Sequence[Stay]], *, now_ms: int,
    tz_name: str,
) -> dict[K, LabelResult]:
    """`labels` of one person's places, in which a home they no longer sleep at is none once they
    sleep at another. Who sleeps at no home that is known keeps every label."""
    nights = {key: nights_at(stays[key], now_ms=now_ms, tz_name=tz_name)
              for key, label in labels.items() if label.kind == "home"}
    if not any(sum(ago < RECENT_NIGHTS for ago in at) >= HOME_NIGHTS for at in nights.values()):
        return dict(labels)
    return {
        key: replace(label, kind="unlabeled", confidence=0.0, most_recent_support_ts=None)
        if key in nights and not nights[key] else label
        for key, label in labels.items()}
