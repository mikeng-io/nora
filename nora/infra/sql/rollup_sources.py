"""What the rows of one unit's Rollup rest on. A row inherits the limits of every source inside its
interval, and only the distinct limits matter: a unit has a handful, however long its Record is."""

from __future__ import annotations

import json
from bisect import bisect_right
from collections.abc import Iterable, Mapping
from typing import Any

from nora.domain.graph_registration import InputScope
from nora.domain.lineage import ROW, Lineage, split_room

#: One source: what a row names it by, when it began and ended, its exposure and lineage text.
SourceRow = tuple[Any, Any, Any, Any, str | None]
_ALWAYS = (float("-inf"), float("inf"))


class _Spans:
    """The intervals of one limit, asked whether any of them touches another interval."""

    def __init__(self, spans: Iterable[tuple[Any, Any]]) -> None:
        self._starts: list[Any] = []
        self._latest: list[Any] = []
        for start, end in sorted(spans):
            self._starts.append(start)
            self._latest.append(max(end, self._latest[-1]) if self._latest else end)

    def touch(self, low: int, high: int) -> bool:
        started = bisect_right(self._starts, high)
        return started > 0 and bool(self._latest[started - 1] >= low)


class RollupSources:
    """The sources of one unit in one build, read once for all of its rows."""

    def __init__(self) -> None:
        self._spans: dict[tuple[str, Any], dict[InputScope, _Spans]] = {}

    def add(self, kind: str, rows: Iterable[SourceRow]) -> None:
        """Keep the sources of one kind; without a beginning and end, one counts at any time."""
        parsed: dict[tuple[Any, str | None], InputScope] = {}
        held: dict[tuple[str, Any], dict[InputScope, list[tuple[Any, Any]]]] = {}
        for name, start, end, exposure, lineage in rows:
            limit = parsed.get((exposure, lineage))
            if limit is None:
                limit = InputScope(exposure, Lineage.from_json(json.loads(lineage or "null")))
                parsed[exposure, lineage] = limit
            span = _ALWAYS if start is None else (start, end)
            held.setdefault((kind, name), {}).setdefault(limit, []).append(span)
        for key, limits in held.items():
            self._spans[key] = {limit: _Spans(spans) for limit, spans in limits.items()}

    def limits(self, table: str, row: Mapping[Any, Any]) -> frozenset[InputScope]:
        """The distinct limits `row` inherits from the sources inside its interval."""
        keys: set[tuple[str, Any]] = set()
        for entry in Lineage.from_json(row["build_lineage"]).section(ROW):
            if entry.kind == "presence":
                keys |= {("stay", entry.subject), ("home", entry.subject)}
            elif entry.kind == "message" and entry.origin:
                keys.add(("message", split_room(entry.origin)))
            elif entry.kind == "social":
                keys.add(("social", entry.subject))
        if table == "rollup_response" and row["reactions"]:
            keys.add(("reaction", row["message_id"]))
        low, high = row["valid_from_ms"], row["valid_to_ms"]
        return frozenset(limit for key in keys for limit, spans in self._spans.get(key, {}).items()
                         if spans.touch(low, high))
