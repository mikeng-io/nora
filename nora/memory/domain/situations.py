"""The situations of a unit as somebody asks for them: what is asked, how well the words that are
shown of each answer it, and the place each has (docs/design/api/contracts.md «Reading»)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from math import isfinite, log

from nora.domain.api import InvalidCursorError, decode_cursor, encode_cursor
from nora.memory.domain.time_trigger import aware_instant

#: As the search of the graph weighs words: one this far below the rarest says nothing beside it,
#: and a row is found when it holds this part of the weight of the rarest.
_COMMON, _FOUND = 0.25, 0.5


def storable(key: str) -> bool:
    """Whether a row could have the id `key`: one that no stored text can hold is nobody's."""
    return key.isprintable()


@dataclass(frozen=True, slots=True)
class SituationsAsked:
    """Which of a unit's open situations are looked for; each part that is given narrows them."""

    #: The handle of a shared room they were told in.
    room: str | None = None
    words: str | None = None
    #: The id of a person, or of a thing the graph holds.
    about: str | None = None
    #: Whether those that are quiet are among them.
    quiet: bool = False

    def tag(self, unit: str) -> str:
        """What a cursor is bound to, so that it goes on only with the question it came from."""
        asked = json.dumps([unit, self.room, self.words, self.about, self.quiet])
        return hashlib.sha256(asked.encode()).hexdigest()[:16]


@dataclass(frozen=True, slots=True)
class SituationPlace:
    """One found situation: whether what it is called matched the words, how well it matched, and
    when it was last told of. Without words all match alike, so the newest comes first."""

    graph_id: str
    at: datetime
    named: bool = False
    score: float = 0.0

    def sort(self) -> tuple[bool, float, float, str]:
        return not self.named, -self.score, -self.at.timestamp(), self.graph_id

    def cursor(self, tag: str) -> str:
        return encode_cursor({"q": tag, "n": self.named, "s": self.score,
                              "t": self.at.isoformat(), "i": self.graph_id})

    @classmethod
    def from_cursor(cls, token: str, tag: str) -> SituationPlace:
        data = decode_cursor(token)
        key, at, named, score = (data.get(part) for part in ("i", "t", "n", "s"))
        instant = aware_instant(at)
        if (set(data) != {"q", "n", "s", "t", "i"} or data["q"] != tag or instant is None
                or not isinstance(key, str) or not storable(key) or not isinstance(named, bool)
                or isinstance(score, bool) or not isinstance(score, int | float)
                or not isfinite(score)):
            raise InvalidCursorError("invalid cursor")
        return cls(key, instant, named, float(score))


def matches(
    asked: Collection[str], shown: Sequence[tuple[Collection[str], Collection[str]]],
) -> tuple[tuple[bool, float] | None, ...]:
    """For each of `shown`, the words it is called by and those of all its texts: whether its name
    answers what is `asked` and how well it does, or None. The fewer hold a word, the more it
    counts, of these alone, so that no weight tells of a word that is not shown."""
    held = {word: sum(word in every for _, every in shown) for word in set(asked)}
    weights = {word: log(1 + (len(shown) - count + 0.5) / (count + 0.5))
               for word, count in held.items() if count}
    rarest = max(weights.values(), default=0.0)
    weights = {word: weight for word, weight in weights.items() if weight >= _COMMON * rarest}

    def weighed(words: Collection[str]) -> float:
        return sum(weight for word, weight in sorted(weights.items()) if word in words)

    found = ((weighed(name), weighed(every)) for name, every in shown)
    return tuple((name >= _FOUND * rarest, every) if weights and every >= _FOUND * rarest else None
                 for name, every in found)
