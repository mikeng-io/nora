"""One reader for every time she writes, accepting the form she reads."""

import re
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

#: Step 4 of mikeng-io/nora-work issue 206 replaces it with the setting `[cognition] timezone`.
HER_ZONE = ZoneInfo("Asia/Hong_Kong")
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
