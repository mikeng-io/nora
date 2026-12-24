"""What a person reads of a claim at a glance: its short name, and a fact's attribute and value.

The writer of the claim writes it beside the note, once. It is optional: one that does not fit is
left out and its claim is stored all the same."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import get_args

from nora.memory.domain.graph import ClaimAttribute

SHORT_NAME_MAX = 60
VALUE_MAX = 80
#: The parts people read; a lesson, a skill, a grade and a sighting have no name of this kind.
NAMED_PARTS = ("fact", "trait", "guess", "situation")


@dataclass(frozen=True, slots=True)
class ClaimLabel:
    short_name: str | None = None
    attribute: ClaimAttribute | None = None
    value: str | None = None


def claim_label(raw: Mapping[str, object], part: str) -> ClaimLabel:
    """The label among a writer's fields: each part of it only where it fits, else None."""
    if part not in NAMED_PARTS:
        return ClaimLabel()
    name = _line(raw.get("short_name"), SHORT_NAME_MAX)
    value = _line(raw.get("value"), VALUE_MAX) if part == "fact" else None
    attribute = next((a for a in get_args(ClaimAttribute) if a == raw.get("attribute")), None)
    if value is None or attribute is None:
        return ClaimLabel(name)
    return ClaimLabel(name, attribute, value)


def _line(value: object, longest: int) -> str | None:
    text = " ".join(value.split()) if isinstance(value, str) else ""
    return text if 0 < len(text) <= longest else None
