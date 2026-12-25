"""Share minute precision and a numeric offset between the clock and its tool."""

from __future__ import annotations

import os
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def local_now() -> datetime:
    """The one clock read both surfaces use: now, in the process's own zone."""
    return datetime.now().astimezone()


def local_zone() -> ZoneInfo | None:
    """Use the process zone source that supplies local time, returning None when no IANA key is
    known."""
    name = os.environ.get("TZ", "").lstrip(":")
    if not name:
        _, found, name = os.path.realpath("/etc/localtime").partition("zoneinfo/")
        if not found:
            return None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return None


def zone_key(now: datetime) -> str | None:
    """Prefer the clock's IANA key. Use the process zone only if its offset matches at that instant,
    otherwise return None."""
    key = getattr(now.tzinfo, "key", None)
    if isinstance(key, str) and key:
        return key
    zone = local_zone()
    if zone is None or zone.utcoffset(now) != now.utcoffset():
        return None
    return zone.key


def state_time(now: datetime) -> str:
    key = zone_key(now)  # the weekday, or "on Monday" has to be worked out from the date
    return f"{now:%a} {now.isoformat(timespec='minutes')}" + (f" ({key})" if key else "")
