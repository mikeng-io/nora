"""What a situation asks of people, and which of them are matters that people are shown.

The sort is one word of a closed list. A matter still wants something or is still to come;
everything else was only noticed (docs/design/cognition/claims.md «Situations»)."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, time, timedelta, tzinfo
from typing import Final, Literal
from zoneinfo import ZoneInfo

from nora.domain.time_text import ZONE
from nora.memory.domain.situation_ends import EXCHANGE_AGE

PLAN: Final = "plan"
SORTS: Final = (PLAN, "question", "ongoing", "noticed")
MATTERS: Final = SORTS[:3]
#: The sorts that are about something to come, which is over at some time.
AHEAD: Final = SORTS[:2]
#: A plan or a question without an end is over once nothing was said of it for so long.
SILENT_FOR: Final = EXCHANGE_AGE
_PIECES = re.compile(r"[\u3400-\u9fff]+|\d+(?:\.\d+)+|[^\W_\u3400-\u9fff]+")

MatterRefusal = Literal["same_matter"]
#: The values of `claim.sort`, as `SORTS` lists them.
MatterSort = Literal["plan", "question", "ongoing", "noticed"]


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


def is_over(
    sort: str | None, valid_from: datetime | None, valid_to: datetime | None,
    last_said: datetime | None, now: datetime, *, held: bool = False,
) -> bool:
    """Whether an open matter is no longer shown as one: its time has passed, or it is a plan or a
    question without an end that nothing was said of for long, or a plan nothing was said of since
    the day it began on, and no open intention rests on it."""
    if valid_to is not None:
        return valid_to <= now
    if sort not in AHEAD or held or last_said is None:
        return False
    if sort == PLAN and valid_from is not None:
        day_over = last_day(valid_from + timedelta(microseconds=1), ZoneInfo(ZONE))[1]
        if last_said <= day_over <= now:
            return True
    return last_said <= now - SILENT_FOR


@dataclass(frozen=True, slots=True)
class Named:
    """What a matter is called and what its note says, by the words in them."""

    name: frozenset[str]
    all: frozenset[str]


def named(name: str, says: str) -> Named:
    words = _pieces(name)
    return Named(words, words | _pieces(says))


def worn(matters: Sequence[Named]) -> frozenset[str]:
    """The words so many matters have that they tell none from another, such as "not yet"."""
    seen = Counter(word for one in matters for word in one.all)
    return frozenset(word for word, times in seen.items() if times > max(3, len(matters) // 4))


def sounds_alike(one: Named, other: Named, common: frozenset[str] = frozenset()) -> bool:
    """Whether two matters may be one, so that a writer is asked: two or more of the words one is
    called by stand in the other's note, and they are not few of them. The answer is the
    writer's."""
    def within(name: frozenset[str], note: frozenset[str]) -> bool:
        words = name - common
        shared = len(words & note)
        return shared >= 2 and 5 * shared >= 2 * len(words)

    return within(one.name, other.all) or within(other.name, one.all)


def _pieces(text: str) -> frozenset[str]:
    # Chinese has no gaps between words, so it is compared by pairs of characters.
    found: set[str] = set()
    for piece in _PIECES.findall(text.casefold()):
        if "\u3400" <= piece[0] <= "\u9fff":
            found.update(piece[at:at + 2] for at in range(max(1, len(piece) - 1)))
        elif len(piece) > 3 or piece[0].isdigit():
            found.add(piece)
    return frozenset(found)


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
