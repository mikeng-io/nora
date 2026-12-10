"""A room's membership as a platform read saw it, one row per change.

Presence lineage reads the roster live; recording it lets a past time be
read. An unreadable read is its own state, never an empty room; the roster
at T is the room's newest row observed at or before T."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Literal

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.ports import Roster
from nora.infra.sql.engine import sql_clock
from nora.infra.sql.metadata import METADATA

__all__ = ["ROOM_ROSTER", "SqlRoomRosterStore", "canonical_members"]

#: `members` is each member's id forms, canonically sorted; SQL NULL exactly
#: when the read could not see the room, which is never an empty room.
ROOM_ROSTER = sa.Table(
    "room_roster",
    METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("platform", sa.Text, nullable=False),
    sa.Column("conversation_id", sa.Text, nullable=False),
    sa.Column("status", sa.Text, nullable=False),
    sa.Column("members", pg.JSONB(none_as_null=True), nullable=True),
    sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("clock_timestamp()")),
    sa.CheckConstraint("status IN ('ok', 'unreadable')", name="room_roster_status_check"),
    sa.CheckConstraint(
        "(status = 'ok') = (members IS NOT NULL)", name="room_roster_members_check",
    ),
    sa.Index("idx_room_roster_room_observed", "platform", "conversation_id", "observed_at"),
)

Members = list[list[str]]


def canonical_members(members: Iterable[frozenset[str]]) -> Members:
    """Each member's id forms sorted, the members sorted: one value per
    membership, whatever order the platform listed it in."""
    return sorted(sorted(account) for account in members)


def _state(roster: Roster) -> tuple[Literal["ok", "unreadable"], Members | None]:
    if not roster.available:
        return "unreadable", None
    return "ok", canonical_members(roster.members)


class SqlRoomRosterStore:
    """Writes and reads `room_roster`."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def record(
        self, *, platform: str, conversation_id: str, roster: Roster, observed_at: datetime,
    ) -> bool:
        """Append `roster` unless the room's newest row already holds the same
        state. Returns whether a row was written. Serialised per room, so two
        reads of one change write one row."""
        status, members = _state(roster)
        async with self._engine.begin() as conn:
            await conn.execute(
                sa.text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"room_roster:{platform}:{conversation_id}"},
            )
            last = (await conn.execute(
                sa.select(ROOM_ROSTER.c.status, ROOM_ROSTER.c.members)
                .where(ROOM_ROSTER.c.platform == platform,
                       ROOM_ROSTER.c.conversation_id == conversation_id)
                .order_by(ROOM_ROSTER.c.observed_at.desc(), ROOM_ROSTER.c.id.desc())
                .limit(1)
            )).one_or_none()
            if last is not None and (last.status, last.members) == (status, members):
                return False
            await conn.execute(sa.insert(ROOM_ROSTER).values(
                platform=platform, conversation_id=conversation_id, status=status,
                members=members, observed_at=sql_clock(conn, observed_at),
            ))
        return True

    @staticmethod
    async def roster_at(
        conn: AsyncConnection, *, platform: str, conversation_id: str, at: datetime,
    ) -> Roster | None:
        """The room's roster as last seen at or before `at`: `None` when no
        read was recorded by then, which is unavailable, never an empty room.
        A recorded unreadable read is `Roster(available=False)`."""
        row = (await conn.execute(
            sa.select(ROOM_ROSTER.c.status, ROOM_ROSTER.c.members)
            .where(ROOM_ROSTER.c.platform == platform,
                   ROOM_ROSTER.c.conversation_id == conversation_id,
                   ROOM_ROSTER.c.observed_at <= at)
            .order_by(ROOM_ROSTER.c.observed_at.desc(), ROOM_ROSTER.c.id.desc())
            .limit(1)
        )).one_or_none()
        if row is None:
            return None
        if row.status != "ok":
            return Roster(available=False)
        return Roster(available=True, members=tuple(frozenset(m) for m in row.members))
