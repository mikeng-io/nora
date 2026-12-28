"""The record of how each outside source fares, kept in memory."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

from nora.domain.ports import HealthTransition

__all__ = ["HealthRow", "InMemorySourceHealthLog"]


@dataclass(frozen=True)
class HealthRow:
    source: str
    scope: str
    event: str
    outcome: str
    at_ms: int
    detail: str = ""


class InMemorySourceHealthLog:
    def __init__(self) -> None:
        self.rows: list[HealthRow] = []
        #: Set True to make every `record` answer False, as a failed INSERT does.
        self.fail = False

    async def record(
        self, *, source: str, scope: str, event: Any, outcome: str, at_ms: int,
        detail: str = "",
    ) -> bool:
        if self.fail:
            return False
        self.rows.append(HealthRow(
            source=source, scope=scope, event=str(event), outcome=outcome,
            at_ms=at_ms, detail=detail,
        ))
        return True

    async def transitions(
        self, *, source: str, since_ms: int,
    ) -> tuple[HealthTransition, ...] | None:
        if self.fail:
            return None
        rows = []
        markers: dict[str, Literal["session", "clean_probe"]] = {
            "session": "session", "clean_probe": "clean_probe",
        }
        for row in sorted(self.rows, key=lambda row: row.at_ms):
            if row.source != source or row.event != "transition" or row.at_ms < since_ms:
                continue
            marker = markers.get(row.detail)
            backoff = (re.search(r"(?:^| )([0-9]+)s\Z", row.detail)
                       if row.outcome == "backed_off" else None)
            rows.append(HealthTransition(
                row.scope, row.outcome, row.at_ms, marker, int(backoff[1]) if backoff else None,
            ))
        return tuple(rows)

    def outcomes(self, source: str) -> list[str]:
        return [r.outcome for r in self.rows if r.source == source]
