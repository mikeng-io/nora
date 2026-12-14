"""Share one formatter between context and clock_read. Name the clock's city only when the zone
supplies one. UTC and unknown zones imply no location."""

from __future__ import annotations

import os
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

#: The IANA areas whose zones are named for a city (`Asia/Hong_Kong`). The rest
#: (`UTC`, `Etc/GMT+8`) name an offset, and an offset is not a place.
_PLACE_AREAS = frozenset({
    "Africa", "America", "Antarctica", "Asia", "Atlantic", "Australia",
    "Europe", "Indian", "Pacific",
})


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


def zone_place(key: str) -> str | None:
    """The city an IANA zone is named for (`America/Argentina/Buenos_Aires` is
    Buenos Aires), or None for a zone that names an offset."""
    area, _, rest = key.partition("/")
    if area not in _PLACE_AREAS or not rest:
        return None
    return rest.rsplit("/", 1)[-1].replace("_", " ")


def state_time(now: datetime) -> str:
    """«Wednesday 23 September 2026, 23:07, Hong Kong time (HKT, Asia/Hong_Kong)»:
    the weekday, date, time, and whatever of the zone can be named."""
    stamp = now.strftime("%A %-d %B %Y, %H:%M")
    key = zone_key(now)
    if key is None:
        return f"{stamp} ({now.tzname()})"
    place = zone_place(key)
    where = f", {place} time" if place else ""
    return f"{stamp}{where} ({now.tzname()}, {key})"
