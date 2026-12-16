"""Match PostgreSQL checks and reject duplicate IDs even when domain construction is bypassed to
enforce append-only writes. Select newest decisions by descending timestamp then ID for
deterministic millisecond ties. Reverse the limited set for chronological display."""

from __future__ import annotations

from collections.abc import Sequence

from nora.domain.decision_log import (
    REASON_MAX_CHARS,
    RECENT_LIMIT,
    VERDICTS,
    WRITERS,
    DecisionRow,
)


class DuplicateDecisionError(Exception):
    """Distinguish ID reuse from malformed input so callers can detect append-only violations as
    with a SQL primary key."""


class InMemoryDecisionLogStore:
    def __init__(self) -> None:
        self._rows: dict[str, DecisionRow] = {}

    async def append(self, *, row: DecisionRow) -> None:
        if row.id in self._rows:
            raise DuplicateDecisionError(
                f"decision {row.id} is already logged; the decision log is "
                "append-only and never rewrites a row"
            )
        # Mirror writer, verdict and reason checks for values obtained outside DecisionRow
        # validation.
        if row.writer not in WRITERS:
            raise ValueError("decision_log_writer_is_known_check")
        if row.verdict not in VERDICTS:
            raise ValueError("decision_log_verdict_is_known_check")
        if len(row.reason) > REASON_MAX_CHARS:
            raise ValueError("decision_log_reason_fits_the_block_check")
        self._rows[row.id] = row

    async def recent(
        self, *, conversation_id: str, since_ms: int, limit: int = RECENT_LIMIT,
    ) -> tuple[DecisionRow, ...]:
        return self._window(
            [r for r in self._rows.values() if r.conversation_id == conversation_id],
            since_ms=since_ms, limit=limit,
        )

    async def recent_for_unit(
        self, *, unit: str, since_ms: int,
        writers: Sequence[str] = (), limit: int = RECENT_LIMIT,
    ) -> tuple[DecisionRow, ...]:
        # Filter writers before limiting as SQL does or unrelated rows can starve the requested
        # writers.
        return self._window(
            [
                r for r in self._rows.values()
                if r.unit == unit
                and (not writers or r.writer in writers)
            ],
            since_ms=since_ms, limit=limit,
        )

    @staticmethod
    def _window(
        rows: list[DecisionRow], *, since_ms: int, limit: int,
    ) -> tuple[DecisionRow, ...]:
        inside = sorted(
            (r for r in rows if r.ts >= since_ms), key=lambda r: (r.ts, r.id),
        )
        # Take the newest tail. Return nothing for nonpositive limits because Python's negative zero
        # slice returns everything while SQL LIMIT 0 returns nothing.
        return tuple(inside[-limit:]) if limit > 0 else ()
