"""Parse calendar intervals supplied to read tools."""

import re
from datetime import date, datetime, timedelta, timezone

_HKT = timezone(timedelta(hours=8), "HKT")
_BARE_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_MS_DAY = 86_400_000


def _instant(text: str) -> tuple[int, bool]:
    """`(epoch ms, was_a_bare_date)`. A date is its Hong Kong midnight; a time
    with no offset is Hong Kong time."""
    text = text.strip()
    if _BARE_DATE.fullmatch(text):
        d = date.fromisoformat(text)
        return int(datetime(d.year, d.month, d.day, tzinfo=_HKT).timestamp() * 1000), True
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=_HKT)
    return int(moment.timestamp() * 1000), False


def parse_interval(text: str) -> tuple[int, int]:
    """`[start_ms, end_ms)` of an ISO 8601 interval: `2026-09-01` (that day),
    or `start/end`, each a date or a date and time. A bare END date includes
    that whole day; a lone date-time is that instant. Raises `ValueError` on
    anything else, so a malformed interval is never read as «everything»."""
    parts = str(text).split("/")
    if len(parts) not in (1, 2) or not all(p.strip() for p in parts):
        raise ValueError(text)
    try:
        start, start_bare = _instant(parts[0])
        if len(parts) == 1:
            end = start + (_MS_DAY if start_bare else 1)
        else:
            end, end_bare = _instant(parts[1])
            end += _MS_DAY if end_bare else 0
    except (OverflowError, OSError) as exc:
        raise ValueError(text) from exc
    if end <= start:
        raise ValueError(text)
    return start, end
