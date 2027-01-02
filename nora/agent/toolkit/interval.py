"""Parse calendar intervals supplied to read tools."""

import re
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

_BARE_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def _instant(text: str, zone: ZoneInfo) -> tuple[datetime, bool]:
    """Interpret bare dates and offset-free times in `zone` and flag bare dates."""
    text = text.strip()
    if _BARE_DATE.fullmatch(text):
        return datetime.combine(date.fromisoformat(text), time.min, zone), True
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=zone)
    return moment, False


def _end_of(day: datetime) -> int:
    """Where the next day on the calendar begins: a day with a clock change is no 24 hours."""
    if day.date() == date.max:  # "until whenever": no day comes after it
        return _ms(day) + 86_400_000
    return _ms(day + timedelta(days=1))


def parse_interval(text: str, zone: ZoneInfo) -> tuple[int, int]:
    """Return a half-open millisecond interval. A bare end date includes the whole day. Reject
    malformed ranges so they cannot select all history."""
    parts = str(text).split("/")
    if len(parts) not in (1, 2) or not all(p.strip() for p in parts):
        raise ValueError(text)
    try:
        first, bare = _instant(parts[0], zone)
        start = _ms(first)
        if len(parts) == 1:
            end = _end_of(first) if bare else start + 1
        else:
            last, bare = _instant(parts[1], zone)
            end = _end_of(last) if bare else _ms(last)
    except (OverflowError, OSError) as exc:
        raise ValueError(text) from exc
    if end <= start:
        raise ValueError(text)
    return start, end
