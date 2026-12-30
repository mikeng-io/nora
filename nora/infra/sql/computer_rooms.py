"""The rooms of the computer's work as conditions of its queries, and what is queued for them."""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.computer_rooms import UNIT_PASS_ACTOR
from nora.domain.computer_tasks import QUEUED, RUNNING, ComputerTask
from nora.infra.sql.computer_tasks import _row
from nora.infra.sql.schema import COMPUTER_TASKS as T


def in_rooms(
    platform: sa.ColumnElement[str], conversation_id: sa.ColumnElement[str],
    rooms: Collection[str],
) -> sa.ColumnElement[bool]:
    return (platform + ":" + conversation_id).in_(sorted(rooms))


def from_rooms(
    platform: sa.ColumnElement[str], conversation_id: sa.ColumnElement[str],
    actor: sa.ColumnElement[str], rooms: Collection[str],
) -> sa.ColumnElement[bool]:
    """Work that one of `rooms` asked for (`work_rooms`)."""
    return sa.and_(in_rooms(platform, conversation_id, rooms), actor != UNIT_PASS_ACTOR)


def names_only(kept: Any, rooms: Collection[str]) -> sa.ColumnElement[bool]:
    """A kept list of rooms that names some, and none beside `rooms`."""
    # A bare text counts as contained in a list that has it.
    return sa.and_(sa.func.jsonb_typeof(kept) == "array", kept != sa.literal([], pg.JSONB),
                   kept.contained_by(sa.literal(sorted(rooms), pg.JSONB)))


def tasks_from_rooms(rooms: Collection[str]) -> sa.ColumnElement[bool]:
    """Queued work that is from `rooms` alone (`task_rooms`)."""
    origin = T.c.origin
    return sa.func.coalesce(sa.case(
        (origin.has_key("rooms"), names_only(origin["rooms"], rooms)),
        else_=from_rooms(origin["platform"].astext, origin["conversation_id"].astext,
                         sa.func.coalesce(origin["actor"].astext, ""), rooms)), sa.false())


class SqlRoomTasks:
    """Satisfies `nora.domain.computer_context.RoomTasks`."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def open_in_rooms(
        self, *, scopes: Collection[str], rooms: Collection[str], limit: int,
    ) -> list[ComputerTask]:
        stmt = (sa.select(T)
                .where(T.c.scope.in_(scopes), T.c.status.in_((QUEUED, RUNNING)),
                       tasks_from_rooms(rooms))
                .order_by(T.c.created_at).limit(limit))
        async with self._engine.connect() as conn:
            return [_row(r) for r in (await conn.execute(stmt)).all()]
