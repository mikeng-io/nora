"""What a situation asks of people, and which of them are matters that people are shown.

The sort is one word of a closed list. A matter still wants something or is still to come;
everything else was only noticed (docs/design/cognition/claims.md «Situations»)."""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime, time, timedelta, tzinfo
from typing import Final, Literal

PLAN: Final = "plan"
SORTS: Final = (PLAN, "question", "ongoing", "noticed")
MATTERS: Final = SORTS[:3]

MatterRefusal = Literal["same_matter"]


def stated_sort(word: object) -> str | None:
    """The sort a writer gave; None for none and for a word that is not in the list."""
    text = word.strip().lower() if isinstance(word, str) else ""
    return text if text in SORTS else None


def is_matter(
    sort: str | None, valid_from: datetime | None, valid_to: datetime | None, now: datetime, *,
    held: bool,
) -> bool:
    """Whether an open situation is a matter. One nobody gave a sort is while it is still to
    begin or to end, or while an open intention rests on it (`held`)."""
    if sort is not None:
        return sort in MATTERS
    return held or any(at is not None and at > now for at in (valid_from, valid_to))


def last_day(valid_to: datetime, zone: tzinfo) -> tuple[datetime, datetime]:
    """The local day something ends on, after its first moment and up to its last: what ends at
    midnight ends with the day before."""
    day = (valid_to.astimezone(zone) - timedelta(microseconds=1)).date()
    begins = datetime.combine(day, time(), zone)
    return begins, datetime.combine(day + timedelta(days=1), time(), zone)


def same_company(
    people: Collection[str | None], room: str | None, others: Collection[str | None],
    their_room: str | None,
) -> bool:
    """Whether two plans have somebody in common, or one names nobody and both are of one room."""
    mine, theirs = {p for p in people if p}, {p for p in others if p}
    return bool(mine & theirs) or ((not mine or not theirs) and room == their_room)
