"""Share minute precision and a numeric offset between the clock and its tool."""

from __future__ import annotations

from datetime import datetime


def state_time(now: datetime) -> str:
    """`now` in the zone it carries, which names itself where it is one of the tz database."""
    key = getattr(now.tzinfo, "key", None)
    # The weekday, or "on Monday" has to be worked out from the date.
    return f"{now:%a} {now.isoformat(timespec='minutes')}" + (f" ({key})" if key else "")
