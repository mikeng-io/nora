"""How well the words that are shown of a row answer those that are asked for."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from math import log

#: As the search of the graph weighs words: one this far below the rarest says nothing beside it,
#: and a row is found when it holds this part of the weight of the rarest.
_COMMON, _FOUND = 0.25, 0.5


def matches(
    asked: Collection[str], shown: Sequence[tuple[Collection[str], Collection[str]]], *,
    among: int | None = None,
) -> tuple[tuple[bool, float] | None, ...]:
    """For each of `shown`, the words it is called by and those of all its texts: whether its name
    answers what is `asked` and how well it does, or None. `among` is how many they are out of,
    where those that hold no word at all were left out."""
    # The fewer hold a word, the more it counts, of these alone, so no weight tells of another one.
    rows = max(len(shown), among or 0)
    held = {word: sum(word in every for _, every in shown) for word in set(asked)}
    weights = {word: log(1 + (rows - count + 0.5) / (count + 0.5))
               for word, count in held.items() if count}
    rarest = max(weights.values(), default=0.0)
    weights = {word: weight for word, weight in weights.items() if weight >= _COMMON * rarest}

    def weighed(words: Collection[str]) -> float:
        return sum(weight for word, weight in sorted(weights.items()) if word in words)

    found = ((weighed(name), weighed(every)) for name, every in shown)
    return tuple((name >= _FOUND * rarest, every) if weights and every >= _FOUND * rarest else None
                 for name, every in found)
