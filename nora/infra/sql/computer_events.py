"""`ComputerEventStore` over SQLAlchemy Core. Shaped like
`nora.infra.sql.tool_call_log`: insert-only. The database enforces it too
(migration `0081_computer_events`'s trigger refuses UPDATE and DELETE).
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.engine import Row
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.computer_events import ComputerEvent, normalise_computer_event
from nora.domain.computer_tasks import current_segment
from nora.infra.sql.act_item_planes import executor_item_planes
from nora.infra.sql.computer_rooms import from_rooms
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.schema import COMPUTER_EVENTS, COMPUTER_SESSIONS
from nora.memory import without_reasoning

_FIELDS = (
    "id", "operation_id", "phase", "created_at", "started_at", "finished_at", "actor",
    "requester_person_id",
    "platform", "conversation_id", "conversation_type", "tag_id", "scope", "tool",
    "path", "trace_id", "span_id", "status", "request", "result", "output_ref",
    "session_id",
)


def _row_to_event(r: Row[*tuple[Any, ...]]) -> ComputerEvent:
    return normalise_computer_event(ComputerEvent(**{f: getattr(r, f) for f in _FIELDS}))


class SqlComputerEventStore:
    """Satisfies `nora.domain.computer_events.ComputerEventStore`."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def append(self, event: ComputerEvent) -> None:
        row = normalise_computer_event(event)
        values = {f: getattr(row, f) for f in _FIELDS}
        for column in ("request", "result", "output_ref"):
            values[column] = without_reasoning(dict(values[column]))
        async with self._engine.begin() as conn:
            values.update(await executor_item_planes(
                conn, COMPUTER_EVENTS, row.id, row.created_at, room=row.conversation_id,
                platform=row.platform, identity=row.requester_person_id,
                task_id=current_segment.get() or row.operation_id, tag=row.tag_id,
            ))
            await conn.execute(sa.insert(COMPUTER_EVENTS).values(**values))

    async def recent(
        self, *, conversation_id: str, since: datetime, limit: int,
        platform: str | None = None,
    ) -> list[ComputerEvent]:
        where = [
            COMPUTER_EVENTS.c.conversation_id == conversation_id,
            COMPUTER_EVENTS.c.created_at >= since,
            graph_visible(COMPUTER_EVENTS),
        ]
        if platform is not None:
            where.append(COMPUTER_EVENTS.c.platform == platform)
        stmt = (
            sa.select(COMPUTER_EVENTS)
            .where(*where)
            .order_by(COMPUTER_EVENTS.c.created_at.desc())
            .limit(limit)
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return [_row_to_event(r) for r in rows]

    async def for_scope(
        self, *, scopes: Collection[str], rooms: Collection[str], since: datetime, limit: int,
    ) -> list[ComputerEvent]:
        legacy = sa.select(COMPUTER_SESSIONS.c.scope).where(
            COMPUTER_SESSIONS.c.stopped_at_detail["workspace_scope"].astext.in_(scopes),
        )
        stmt = (sa.select(COMPUTER_EVENTS)
                .where(sa.or_(COMPUTER_EVENTS.c.scope.in_(scopes),
                              COMPUTER_EVENTS.c.scope.in_(legacy)),
                       from_rooms(COMPUTER_EVENTS.c.platform, COMPUTER_EVENTS.c.conversation_id,
                                  COMPUTER_EVENTS.c.actor, rooms),
                       COMPUTER_EVENTS.c.created_at >= since, graph_visible(COMPUTER_EVENTS))
                .order_by(COMPUTER_EVENTS.c.created_at.desc()).limit(limit))
        async with self._engine.connect() as conn:
            return [_row_to_event(r) for r in (await conn.execute(stmt)).all()]

    async def for_session(
        self, *, session_id: UUID, rooms: Collection[str], limit: int,
    ) -> list[ComputerEvent]:
        stmt = (
            sa.select(COMPUTER_EVENTS)
            .where(COMPUTER_EVENTS.c.session_id == session_id,
                   from_rooms(COMPUTER_EVENTS.c.platform, COMPUTER_EVENTS.c.conversation_id,
                              COMPUTER_EVENTS.c.actor, rooms),
                   graph_visible(COMPUTER_EVENTS))
            .order_by(COMPUTER_EVENTS.c.created_at.desc())
            .limit(limit)
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return [_row_to_event(r) for r in rows]

    async def orphaned_starts(self, *, older_than: datetime, limit: int) -> list[ComputerEvent]:
        finished = COMPUTER_EVENTS.alias("finished")
        stmt = (
            sa.select(COMPUTER_EVENTS)
            .where(
                COMPUTER_EVENTS.c.phase == "started",
                COMPUTER_EVENTS.c.created_at < older_than,
                ~sa.exists().where(
                    finished.c.operation_id == COMPUTER_EVENTS.c.operation_id,
                    finished.c.phase == "finished",
                ),
            )
            .order_by(COMPUTER_EVENTS.c.created_at)
            .limit(limit)
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return [_row_to_event(r) for r in rows]
