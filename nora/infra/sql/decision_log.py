"""Append decisions without replacement because a reused id must not erase an earlier decision.
Propagate errors to the recorder so the store and its raising double expose the same failures.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.decision_log import RECENT_LIMIT, WRITERS, DecisionRow
from nora.infra.sql.schema import DECISION_LOG


def _row(record: sa.Row[tuple[Any, ...]]) -> DecisionRow:
    return DecisionRow(
        id=record.id,
        writer=record.writer,
        platform=record.platform,
        conversation_id=record.conversation_id,
        unit=record.unit,
        note_id=record.note_id,
        verdict=record.verdict,
        reason=record.reason,
        ts=record.ts,
    )


class SqlDecisionLogStore:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def append(self, *, row: DecisionRow) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(sa.insert(DECISION_LOG).values(
                id=row.id,
                writer=row.writer,
                platform=row.platform,
                conversation_id=row.conversation_id,
                unit=row.unit,
                note_id=row.note_id,
                verdict=row.verdict,
                reason=row.reason,
                ts=row.ts,
            ))

    async def recent(
        self, *, conversation_id: str, since_ms: int, limit: int = RECENT_LIMIT,
    ) -> tuple[DecisionRow, ...]:
        """Limit newest rows before reversing so the visible window reads chronologically beside
        the transcript.
        """
        return await self._read(DECISION_LOG.c.conversation_id == conversation_id,
                                since_ms=since_ms, limit=limit)

    async def recent_for_unit(
        self, *, unit: str, since_ms: int,
        writers: Sequence[str] = (), limit: int = RECENT_LIMIT,
    ) -> tuple[DecisionRow, ...]:
        """Apply writer filters before the limit because excluded writers could otherwise
        displace usable decisions from other rooms.
        """
        return await self._read(DECISION_LOG.c.unit == unit,
                                since_ms=since_ms, limit=limit, writers=writers)

    async def _read(
        self, scope: sa.ColumnElement[bool], *, since_ms: int, limit: int,
        writers: Sequence[str] = (),
    ) -> tuple[DecisionRow, ...]:
        where = [scope, DECISION_LOG.c.ts >= since_ms]
        # Retired writers may still have historical rows in the append-only log.
        visible = tuple(w for w in WRITERS if not writers or w in writers)
        where.append(DECISION_LOG.c.writer.in_(visible))
        stmt = (
            sa.select(DECISION_LOG)
            .where(*where)
            .order_by(DECISION_LOG.c.ts.desc(), DECISION_LOG.c.id.desc())
            .limit(limit)
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return tuple(_row(record) for record in reversed(rows))
