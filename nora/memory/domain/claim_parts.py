"""The parts of a claim beside its content: its title, its summary, a fact's attribute and a
situation's sort.

Its writer writes them once, beside the content. Each is optional: one that does not fit is left
out, and the claim is stored all the same."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from nora.memory.domain.attributes import ATTRIBUTES, known_attribute
from nora.memory.domain.matters import stated_sort
from nora.memory.domain.row_header import without_row_header

TITLE_MAX = 60
SUMMARY_MAX = 280
VALUE_MAX = 80
#: What people are shown; a lesson, a skill, a grade and a sighting have no such parts.
WITH_PARTS = ("fact", "trait", "guess", "situation")


@dataclass(frozen=True, slots=True)
class ClaimParts:
    title: str | None = None
    summary: str | None = None
    attribute: str | None = None
    value: str | None = None
    sort: str | None = None

    @property
    def empty(self) -> bool:
        return self == ClaimParts()


def claim_parts(raw: Mapping[str, object], part: str) -> ClaimParts:
    """The parts among a writer's fields: each only where it fits, else None."""
    if part not in WITH_PARTS:
        return ClaimParts()
    title, summary = _line(raw.get("title"), TITLE_MAX), _line(raw.get("summary"), SUMMARY_MAX)
    if part == "situation":
        return ClaimParts(title, summary, sort=stated_sort(raw.get("sort")))
    value = _line(raw.get("value"), VALUE_MAX) if part == "fact" else None
    attribute = known_attribute(raw.get("attribute"))
    if value is None or attribute is None:
        return ClaimParts(title, summary)
    return ClaimParts(title, summary, attribute, value)


def unknown_attribute(raw: Mapping[str, object]) -> bool:
    """Whether a writer used a word the vocabulary lacks, which is worth counting."""
    word = raw.get("attribute")
    return known_attribute(word) is not None and str(word).strip().lower() not in ATTRIBUTES


def _line(value: object, longest: int) -> str | None:
    text = " ".join(without_row_header(value).split()) if isinstance(value, str) else ""
    return text if 0 < len(text) <= longest else None
