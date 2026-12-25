"""How much somebody is likely to have posted since they were last asked about."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


def expected_posts(
    posted_ms: Iterable[int], *, observed_from: datetime, last: datetime, now: datetime,
    tz: ZoneInfo,
) -> float:
    """Posts to expect between `last` and `now`, from the hours of the week they came in."""
    hours = Counter(
        (at.weekday(), at.hour)
        for ts in posted_ms
        if observed_from.timestamp() * 1000 <= ts <= now.timestamp() * 1000
        for at in [datetime.fromtimestamp(ts / 1000, tz=tz)]
    )
    # Integrate the hour-of-week bins over the actual interval;
    # a fractional hour contributes only its observed fraction.
    expected = 0.0
    at = last
    weeks = max(1.0, (now - observed_from).total_seconds() / (7 * 86400))
    while at < now:
        end = min(now, at.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1))
        local = at.astimezone(tz)
        expected += hours[(local.weekday(), local.hour)] / weeks \
            * (end - at).total_seconds() / 3600
        at = end
    return expected
