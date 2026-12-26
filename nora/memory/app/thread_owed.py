"""Who has to do a thread's matter, and for whom."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from nora.memory.app.api_reads import ActivePerson
from nora.memory.app.thread_evidence import NORA
from nora.memory.domain.query_engine import GraphRow


@dataclass(frozen=True)
class ShownOwed:
    """Who has to do a matter and for whom: a person or Nora, each only where they can be named."""

    by: ActivePerson | None = None
    by_nora: bool = False
    to: ActivePerson | None = None
    to_nora: bool = False


def shown_owed(row: GraphRow, people: Mapping[str, ActivePerson]) -> ShownOwed | None:
    """What a claim says of it; an intention is owed otherwise, and says so itself."""
    image = (row.image or {}) if row.kind == "claim" else {}
    by, to = image.get("owed_by"), image.get("owed_to")
    owed = ShownOwed(people.get(by or ""), by == NORA, people.get(to or ""), to == NORA)
    return None if owed == ShownOwed() else owed
