"""The zone Nora lives in: when her day begins, and what a time without an offset means.

A process belongs to one Nora, and her zone counts from her next start. So it is set once, by
whoever starts the process, and everything that reads or writes a time of hers uses `HERS`.
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo


class _HerZone(tzinfo):
    """Answers as the zone that is set now."""

    def __init__(self) -> None:
        self.zone = ZoneInfo("Asia/Hong_Kong")

    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return self.zone.utcoffset(dt)

    def dst(self, dt: datetime | None) -> timedelta | None:
        return self.zone.dst(dt)

    def tzname(self, dt: datetime | None) -> str | None:
        return self.zone.tzname(dt)

    def fromutc(self, dt: datetime) -> datetime:
        return self.zone.fromutc(dt.replace(tzinfo=self.zone)).replace(tzinfo=self)

    def __reduce__(self) -> str:  # a copied or stored time is in the one zone again
        return "HERS"


HERS = _HerZone()


def live_in(name: str) -> None:
    """Set the zone of this process, by its IANA name, before anything of hers is read. Its local
    time is hers too, whatever `TZ` the container was given."""
    HERS.zone = ZoneInfo(name)
    os.environ["TZ"] = name
    time.tzset()


def zone_name() -> str:
    return HERS.zone.key
