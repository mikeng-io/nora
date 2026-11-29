"""The typed projection a canonical judge reads."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

PROJECTION_SCHEMA_VERSION = 1
CITATION_PREFIXES = ("sp:", "db:", "bnd:", "ref:")
PARTS = (
    "scope", "stimulus", "shown", "facts", "did", "happened", "outcome", "final", "earlier",
)


@dataclass(frozen=True, slots=True)
class EvidenceItem:
    """One piece of rendered evidence and the id a verdict may cite."""

    citation: str
    text: str

    def __post_init__(self) -> None:
        if not self.citation.startswith(CITATION_PREFIXES):
            raise ValueError(f"evidence citation requires one of {CITATION_PREFIXES}")
        if len(self.citation.split(None, 1)) != 1:
            raise ValueError("evidence citation is one token")
        if not isinstance(self.text, str):
            raise TypeError("evidence text is a string")


@dataclass(frozen=True, slots=True)
class Projection:
    """What one trial showed, did and caused, already factored for judgement."""

    scope: tuple[EvidenceItem, ...]
    stimulus: EvidenceItem | None
    shown: tuple[EvidenceItem, ...]
    facts: tuple[EvidenceItem, ...]
    did: tuple[EvidenceItem, ...]
    happened: tuple[EvidenceItem, ...]
    outcome: EvidenceItem
    final: EvidenceItem
    earlier: tuple[EvidenceItem, ...]

    @property
    def emitted_ids(self) -> frozenset[str]:
        items = self.scope + self.shown + self.facts + self.did + self.happened + self.earlier
        items += (self.outcome, self.final)
        if self.stimulus is not None:
            items += (self.stimulus,)
        return frozenset(item.citation for item in items)

    @classmethod
    def from_mapping(cls, raw: dict[str, Any]) -> Projection:
        """Build one projection from plain YAML/JSON-shaped data."""
        if set(raw) != set(PARTS):
            raise ValueError(f"projection requires exactly {PARTS}")

        def item(value: Any) -> EvidenceItem:
            if not isinstance(value, dict) or set(value) != {"citation", "text"}:
                raise ValueError("an evidence item is {citation, text}")
            return EvidenceItem(str(value["citation"]), str(value["text"]))

        def items(name: str) -> tuple[EvidenceItem, ...]:
            value = raw[name]
            if not isinstance(value, list):
                raise ValueError(f"projection {name} is a list")
            return tuple(item(v) for v in value)

        stimulus = raw["stimulus"]
        return cls(
            scope=items("scope"),
            stimulus=None if stimulus is None else item(stimulus),
            shown=items("shown"),
            facts=items("facts"),
            did=items("did"),
            happened=items("happened"),
            outcome=item(raw["outcome"]),
            final=item(raw["final"]),
            earlier=items("earlier"),
        )
