"""The parts of a claim beside its content: its title, its summary, a fact's attribute and a
situation's sort.

Its writer writes them once, beside the content. Each is optional: one that does not fit is left
out, and the claim is stored all the same."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import time
from typing import cast, get_args

from nora.domain.prompt import HKT
from nora.memory.domain.attributes import ATTRIBUTES, known_attribute
from nora.memory.domain.events import PartOfDay
from nora.memory.domain.matters import stated_sort
from nora.memory.domain.row_header import without_row_header
from nora.memory.domain.time_trigger import aware_instant

TITLE_MAX = 60
SUMMARY_MAX = 280
VALUE_MAX = 80
#: What people are shown; a lesson, a skill, a grade and a sighting have no such parts.
WITH_PARTS = ("fact", "trait", "guess", "situation")

_HAN = re.compile(r"[\u3400-\u9fff]")


@dataclass(frozen=True, slots=True)
class ClaimParts:
    title: str | None = None
    summary: str | None = None
    attribute: str | None = None
    value: str | None = None
    sort: str | None = None
    part_of_day: PartOfDay | None = None

    @property
    def empty(self) -> bool:
        return self == ClaimParts()


def claim_parts(raw: Mapping[str, object], part: str) -> ClaimParts:
    """The parts among a writer's fields: each only where it fits, else None."""
    if part not in WITH_PARTS:
        return ClaimParts()
    title, summary = _line(raw.get("title"), TITLE_MAX), _line(raw.get("summary"), SUMMARY_MAX)
    if part == "situation":
        return ClaimParts(title, summary, sort=stated_sort(raw.get("sort")),
                          part_of_day=_part_of_day(raw))
    value = _line(raw.get("value"), VALUE_MAX) if part == "fact" else None
    attribute = known_attribute(raw.get("attribute"))
    if value is None or attribute is None:
        return ClaimParts(title, summary)
    return ClaimParts(title, summary, attribute, value)


def left_the_language(summary: str | None, language: str) -> bool:
    """Whether a summary asked for in Chinese has no Chinese in it. Other languages are not told
    apart, and a title is not looked at, for a name keeps its own script."""
    return (summary is not None and language.split("-")[0] in ("zh", "yue")
            and _HAN.search(summary) is None)


def _part_of_day(raw: Mapping[str, object]) -> PartOfDay | None:
    """The part of the day it begins on, only where no hour was given with that day."""
    begins, word = aware_instant(raw.get("valid_from")), raw.get("part_of_day")
    if begins is None or begins.astimezone(HKT).time() != time.min or not isinstance(word, str):
        return None
    word = word.strip().lower()
    return cast("PartOfDay", word) if word in get_args(PartOfDay) else None


def unknown_attribute(raw: Mapping[str, object]) -> bool:
    """Whether a writer used a word the vocabulary lacks, which is worth counting."""
    word = raw.get("attribute")
    return known_attribute(word) is not None and str(word).strip().lower() not in ATTRIBUTES


def _line(value: object, longest: int) -> str | None:
    text = " ".join(without_row_header(value).split()) if isinstance(value, str) else ""
    return text if 0 < len(text) <= longest else None
