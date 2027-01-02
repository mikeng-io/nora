"""One reader for every time she writes and one writer for every time she reads."""

import re
from datetime import UTC, date, datetime, time, tzinfo
from zoneinfo import ZoneInfo

FOLDED = re.compile(
    r"\((?:just now|[^)]*\bago)\)"
    r"|\b(?:HKT|mon|tue|wed|thu|fri|sat|sun)(?:day|sday|nesday|rsday|urday)?\b",
    re.IGNORECASE,
)


_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_DAY = re.compile(rf"\b({'|'.join(_DAYS)})[a-z]*\b", re.IGNORECASE)


def weekday_apart(raw: str, at: datetime) -> int | None:
    """The weekday `raw` is written with, as `date.weekday` counts, where its date `at` is another.
    """
    said = _DAY.search(raw)
    day = _DAYS.index(said[1].lower()) if said else at.weekday()
    return day if day != at.weekday() else None


def names_weekday(raw: str) -> bool:
    return _DAY.search(raw) is not None


def fold_time_text(raw: str) -> str:
    """Drop what a shown time adds for reading: the weekday, the age and the zone name."""
    return " ".join(FOLDED.sub(" ", raw).split())


def local_time(at: datetime, zone: tzinfo | None) -> str:
    """`at` as she reads it: to the minute, in `zone`, with its offset. `read_time` reads it."""
    return at.astimezone(zone).isoformat(timespec="minutes")


def local_ms(ts_ms: int, zone: tzinfo | None) -> str:
    """The same for a time kept as milliseconds; one that is no time is told as unknown."""
    try:
        return local_time(datetime.fromtimestamp(ts_ms / 1000, tz=UTC), zone)
    except (ValueError, OverflowError, OSError):
        return "unknown"


def read_time(
    raw: object, zone: ZoneInfo, *, end_of_day: bool = False, now: datetime | None = None,
) -> datetime | None:
    """A shown or ISO time as an aware instant; one without an offset is of `zone`.

    A date alone is the start of that day, or its end with `end_of_day`.
    """
    if not isinstance(raw, str):
        return None
    text = fold_time_text(raw)
    try:
        day = date.fromisoformat(text)
    except ValueError:
        pass
    else:
        if end_of_day and now and day == now.astimezone(zone).date():
            return now
        return datetime.combine(day, time.max if end_of_day else time.min, zone)
    try:
        at = datetime.fromisoformat(text)
    except ValueError:
        return None
    return at if at.utcoffset() is not None else at.replace(tzinfo=zone)
