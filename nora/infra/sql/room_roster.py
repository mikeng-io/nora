"""A room's membership as a platform read saw it, one row per change.

Presence lineage reads the roster live; recording it lets a past time be
read. An unreadable read is its own state, never an empty room; the roster
at T is the room's newest row observed at or before T."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.ports import Roster
from nora.infra.sql.engine import sql_clock
from nora.infra.sql.metadata import METADATA

__all__ = ["ROOM_ROSTER", "RosterState", "SqlRoomRosterStore", "roster_state"]

#: `members` is each member's id forms, sorted; NULL exactly when the room could not be read.
#: `member_names` maps an id to the names the platform listed, in its order.
#: `outside` holds the ids of `members` who may not read the room; NULL where nobody said.
ROOM_ROSTER = sa.Table(
    "room_roster",
    METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("platform", sa.Text, nullable=False),
    sa.Column("conversation_id", sa.Text, nullable=False),
    sa.Column("status", sa.Text, nullable=False),
    sa.Column("members", pg.JSONB(none_as_null=True), nullable=True),
    sa.Column("member_names", pg.JSONB(none_as_null=True), nullable=True),
    sa.Column("outside", pg.JSONB(none_as_null=True), nullable=True),
    sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("clock_timestamp()")),
    # A row derived from messages for a time before recording began.
    sa.Column("rebuilt", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.CheckConstraint("status IN ('ok', 'unreadable')", name="room_roster_status_check"),
    sa.CheckConstraint(
        "(status = 'ok') = (members IS NOT NULL)", name="room_roster_members_check",
    ),
    sa.CheckConstraint(
        "status = 'ok' OR member_names IS NULL", name="room_roster_member_names_check",
    ),
    sa.CheckConstraint("status = 'ok' OR outside IS NULL", name="room_roster_outside_check"),
    sa.Index("idx_room_roster_room_observed", "platform", "conversation_id", "observed_at"),
)

Members = list[list[str]]
Names = dict[str, list[str]]
RosterState = tuple[Literal["ok", "unreadable"], Members | None, Names | None, list[str] | None]


def roster_state(roster: Roster) -> RosterState:
    """One value per membership, its names and who of it may not read the room, whatever order
    the platform listed the members in; names stay in the platform's order."""
    if not roster.available:
        return "unreadable", None, None, None
    members = sorted(sorted(account) for account in roster.members)
    names = {id_: list(roster.member_names[id_]) for account in members for id_ in account
             if roster.member_names.get(id_)}
    return "ok", members, names or None, sorted(roster.outside)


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
        state = roster_state(roster)
        status, members, names, outside = state
        async with self._engine.begin() as conn:
            await conn.execute(
                sa.text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"room_roster:{platform}:{conversation_id}"},
            )
            clock = sql_clock(conn, None)
            last = (await conn.execute(
                sa.select(ROOM_ROSTER.c.status, ROOM_ROSTER.c.members,
                          ROOM_ROSTER.c.member_names, ROOM_ROSTER.c.outside)
                .where(ROOM_ROSTER.c.platform == platform,
                       ROOM_ROSTER.c.conversation_id == conversation_id,
                       *((ROOM_ROSTER.c.observed_at <= clock,) if clock is not None else ()))
                .order_by(ROOM_ROSTER.c.observed_at.desc(), ROOM_ROSTER.c.id.desc())
                .limit(1)
            )).one_or_none()
            if last is not None and tuple(last) == state:
                return False
            await conn.execute(sa.insert(ROOM_ROSTER).values(
                platform=platform, conversation_id=conversation_id, status=status,
                members=members, member_names=names, outside=outside,
                observed_at=clock or observed_at,
            ))
        return True

    @staticmethod
    async def roster_at(
        conn: AsyncConnection, *, platform: str, conversation_id: str, at: datetime,
    ) -> Roster | None:
        """The room's roster as last seen at or before `at`: `None` when no read was recorded by
        then, which is never an empty room; an unreadable one is `Roster(available=False)`. A
        Discord list from before it said who is `outside` is the server's in full."""
        row = (await conn.execute(
            sa.select(ROOM_ROSTER.c.status, ROOM_ROSTER.c.members, ROOM_ROSTER.c.member_names,
                      ROOM_ROSTER.c.outside)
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
        return Roster(
            available=True, members=tuple(frozenset(m) for m in row.members),
            member_names={id_: tuple(n) for id_, n in (row.member_names or {}).items()},
            outside=frozenset(row.outside or ()),
        )
