"""What a situation asks of people, and which of them are matters that people are shown.

The sort is one word of a closed list. A matter still wants something or is still to come;
everything else was only noticed (docs/design/cognition/claims.md «Situations»)."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo
from typing import Final, Literal
from zoneinfo import ZoneInfo

from nora.domain.time_text import ZONE
from nora.memory.domain.situation_ends import EXCHANGE_AGE

PLAN: Final = "plan"
SORTS: Final = (PLAN, "question", "ongoing", "noticed")
MATTERS: Final = SORTS[:3]
#: A matter without an end leaves the list so long after its day and the last word about it.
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
    held: bool, due: date | None = None,
) -> bool:
    """Whether an open situation is a matter. One nobody gave a sort is while it is still to
    begin, to end or to be done, or while an open intention rests on it (`held`)."""
    if sort is not None:
        return sort in MATTERS
    return held or any(at is not None and at > now for at in (valid_from, valid_to, day_over(due)))


def on_list(
    valid_from: datetime | None, valid_to: datetime | None, last_said: datetime | None,
    now: datetime, *, held: bool = False, due: date | None = None,
) -> bool:
    """Whether an open matter is shown as one: until its end, and without one until it is quiet,
    unless an open intention rests on it. That it is overdue ends nothing."""
    if valid_to is not None:
        return valid_to > now
    return held or last_said is None or max(
        last_said, valid_from or last_said, day_over(due) or last_said) > now - SILENT_FOR


def day_over(due: date | None) -> datetime | None:
    """When the day something is due by is over; what is not done then is overdue."""
    if due is None:
        return None
    return datetime.combine(due + timedelta(days=1), time(), ZoneInfo(ZONE))


def overdue(due: date | None, now: datetime) -> bool:
    return (over := day_over(due)) is not None and over <= now


def stored_day(held: object) -> date | None:
    """A day as a stored row says it."""
    try:
        return date.fromisoformat(held) if isinstance(held, str) else None
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class Named:
    """What a matter is called and what its note says, by the words in them."""

    name: frozenset[str]
    all: frozenset[str]


def named(name: str, says: str) -> Named:
    words = frozenset(words_of(name))
    return Named(words, words.union(words_of(says)))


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


def is_chinese(word: str) -> bool:
    return "\u3400" <= word[0] <= "\u9fff"


def words_of(text: str) -> Iterator[str]:
    """What texts are compared by, in order: words, and of Chinese pairs of characters."""
    for piece in _PIECES.findall(text.casefold()):
        if is_chinese(piece):
            yield from (piece[at:at + 2] for at in range(max(1, len(piece) - 1)))
        elif len(piece) > 3 or piece[0].isdigit():
            yield piece


#: Words that join others and tell nothing themselves: two texts that share one share no matter.
COMMON: Final = frozenset((  # noqa: SIM905
    "that this these those with from into onto than then them they their theirs there here your "
    "yours ours have been were will would could should shall might must what when where which "
    "while whom whose because also just very some such each both about "
    "我哋 你哋 佢哋 我們 你們 他們 她們 呢個 嗰個 這個 那個 "
    "因為 所以 但係 但是 如果 就係 就是").split())


def tells(said: Iterable[str], words: Collection[str]) -> bool:
    """Whether `said` has two of `words`. Chinese pairs that share a character are one word."""
    count, before = 0, ""
    for word in dict.fromkeys(said):
        if word in words and not (is_chinese(word) and before[-1:] == word[0]):
            count, before = count + 1, word
    return count >= 2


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
