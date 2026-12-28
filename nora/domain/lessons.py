"""Unit practices learned from repeated outcomes. Supply all evidence to the pure checks so
refusals can be reproduced independently of storage.
"""

from __future__ import annotations

__all__ = [
    "ECHO_COVERAGE",
    "ECHO_GRAM",
    "LESSON_BODY_MAX_CHARS",
    "LESSON_BODY_MIN_CHARS",
    "LESSON_MAX_ACTIVE",
    "LESSON_MIN_EPISODES",
    "LESSON_UNIT_MAX_CHARS",
    "echoes",
    "normalized_lesson_length",
]

#: Allow headroom above typical Cantonese output because a tight refusal cap makes writes
#: unreliable. Active lessons cost context on every turn.
LESSON_BODY_MAX_CHARS = 400

#: Require enough normalized characters for overlapping runs because punctuation and short
#: fragments evade echo checks.
LESSON_BODY_MIN_CHARS = 12


#: Keep the distinct episode floor even on sparse wakes because a lesson changes future
#: behavior.
LESSON_MIN_EPISODES = 3


#: Active lessons a unit holds at once, and the characters they hold together.
LESSON_MAX_ACTIVE = 12
LESSON_UNIT_MAX_CHARS = 2_400

#: Compare overlapping letter and digit runs after case folding so punctuation, spacing and
#: wrapping cannot hide echoes across scripts.
ECHO_GRAM = 5
ECHO_COVERAGE = 0.8


def _norm(text: str) -> str:
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def normalized_lesson_length(text: str) -> int:
    """Count case-folded letters and digits for the minimum lesson body."""
    return len(_norm(text))


def _grams(text: str) -> frozenset[str]:
    norm = _norm(text)
    if len(norm) <= ECHO_GRAM:
        return frozenset({norm}) if norm else frozenset()
    return frozenset(norm[i:i + ECHO_GRAM] for i in range(len(norm) - ECHO_GRAM + 1))


def echoes(lesson: str, other: str) -> bool:
    """Whether `lesson` restates `other` (see `ECHO_GRAM`, `ECHO_COVERAGE`)."""
    mine = _grams(lesson)
    if not mine:
        return False
    return len(mine & _grams(other)) / len(mine) >= ECHO_COVERAGE
