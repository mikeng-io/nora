"""Where a row of the graph came from, as its own planes say."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from nora.domain.lineage import Lineage


def rooms_of(row: Mapping[Any, Any]) -> frozenset[str]:
    """Every room a row came from: its origin and each one its lineage reached."""
    origin = row.get("origin_room")
    entries = Lineage.from_json(row.get("lineage"), origin=origin).entries()
    return frozenset(room for room in (origin, *(entry.origin for entry in entries)) if room)
