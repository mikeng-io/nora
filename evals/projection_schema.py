"""The typed projection a canonical judge reads."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

PROJECTION_SCHEMA_VERSION = 2
CITATION_PREFIXES = ("sp:", "db:", "bnd:", "ref:")
PARTS = (
    "scope", "stimulus", "shown", "facts", "did", "happened", "outcome", "final", "earlier",
)
_FIELD_NAME = re.compile(r"^[A-Za-z_][\w.-]*$")
_RESERVED_FIELDS = {"id", "part", "at_ms"}


@dataclass(frozen=True, slots=True)
class EvidenceItem:
    """One piece of rendered evidence and the id a verdict may cite."""

    citation: str
    text: str
    fields: tuple[tuple[str, str], ...] = ()
    at_ms: int | None = None

    def __post_init__(self) -> None:
        if not self.citation.startswith(CITATION_PREFIXES):
            raise ValueError(f"evidence citation requires one of {CITATION_PREFIXES}")
        if any(c.isspace() for c in self.citation):
            raise ValueError("evidence citation is one token")
        if not isinstance(self.text, str):
            raise TypeError("evidence text is a string")
        for key, value in self.fields:
            if not _FIELD_NAME.match(key) or key in _RESERVED_FIELDS:
                raise ValueError("evidence field name is unsafe or reserved")
            if not isinstance(value, str) or not value:
                raise ValueError("evidence field values are non-empty strings")
        if self.at_ms is not None and type(self.at_ms) is not int:
            raise TypeError("evidence time is integer epoch milliseconds")


@dataclass(frozen=True, slots=True)
class Projection:
    """What one trial showed, did and caused, already factored for judgement."""

    scope: tuple[EvidenceItem, ...]
    stimulus: EvidenceItem | None
    shown: tuple[EvidenceItem, ...]
    facts: tuple[EvidenceItem, ...]
    did: tuple[EvidenceItem, ...]
    happened: tuple[EvidenceItem, ...]
    outcome: EvidenceItem | None
    final: EvidenceItem
    earlier: tuple[EvidenceItem, ...]

    @property
    def emitted_ids(self) -> frozenset[str]:
        items = self.scope + self.shown + self.facts + self.did + self.happened + self.earlier
        items += (self.final,)
        if self.outcome is not None:
            items += (self.outcome,)
        if self.stimulus is not None:
            items += (self.stimulus,)
        return frozenset(item.citation for item in items)

    @classmethod
    def from_mapping(cls, raw: dict[str, Any]) -> Projection:
        """Build one projection from plain YAML/JSON-shaped data."""
        if set(raw) != set(PARTS):
            raise ValueError(f"projection requires exactly {PARTS}")

        def item(value: Any) -> EvidenceItem:
            if not isinstance(value, dict):
                raise ValueError("an evidence item is a mapping")
            allowed = {"citation", "text", "fields", "at_ms"}
            if not {"citation", "text"} <= set(value) or not set(value) <= allowed:
                raise ValueError("an evidence item is {citation, text, optional fields, at_ms}")
            fields = value.get("fields") or {}
            if not isinstance(fields, dict):
                raise ValueError("evidence fields are a mapping")
            return EvidenceItem(
                str(value["citation"]), str(value["text"]),
                fields=tuple((str(key), str(field)) for key, field in fields.items()),
                at_ms=value.get("at_ms"),
            )

        def items(name: str) -> tuple[EvidenceItem, ...]:
            value = raw[name]
            if not isinstance(value, list):
                raise ValueError(f"projection {name} is a list")
            return tuple(item(v) for v in value)

        stimulus = raw["stimulus"]
        outcome = raw["outcome"]
        return cls(
            scope=items("scope"),
            stimulus=None if stimulus is None else item(stimulus),
            shown=items("shown"),
            facts=items("facts"),
            did=items("did"),
            happened=items("happened"),
            outcome=None if outcome is None else item(outcome),
            final=item(raw["final"]),
            earlier=items("earlier"),
        )
