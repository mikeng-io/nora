"""One reader for every time she writes, accepting the form she reads."""

import re
from datetime import date, datetime, time

from nora.domain.prompt import HKT

ZONE = "Asia/Hong_Kong"
FOLDED = re.compile(
    r"\((?:just now|[^)]*\bago)\)"
    r"|\b(?:HKT|mon|tue|wed|thu|fri|sat|sun)(?:day|sday|nesday|rsday|urday)?\b",
    re.IGNORECASE,
)


def fold_time_text(raw: str) -> str:
    """Drop what a shown time adds for reading: the weekday, the age and the zone name."""
    return " ".join(FOLDED.sub(" ", raw).split())


def read_time(
    raw: object, *, end_of_day: bool = False, now: datetime | None = None,
) -> datetime | None:
    """A shown or ISO time as an aware instant; one without an offset is Hong Kong time.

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
        if end_of_day and now and day == now.astimezone(HKT).date():
            return now
        return datetime.combine(day, time.max if end_of_day else time.min, HKT)
    try:
        at = datetime.fromisoformat(text)
    except ValueError:
        return None
    return at if at.utcoffset() is not None else at.replace(tzinfo=HKT)
