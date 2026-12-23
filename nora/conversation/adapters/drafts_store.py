"""Drafts in Postgres. Every change is one guarded update of one row, so an approval, a newer
draft and a send that race are settled by the row itself, and its notice commits with it."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.conversation.domain.drafts import (
    SEND_LOST_AFTER,
    SENDS_WITHIN,
    WAITS_FOR,
    Draft,
    DraftReason,
    DraftRoom,
    NewDraft,
    StoredState,
)
from nora.domain.changes import draft_change
from nora.infra.sql.changes import publish
from nora.infra.sql.schema_drafts import DRAFTS

_D = DRAFTS.c


def _draft(row: Any) -> Draft:
    return Draft(
        id=row.id, asker=row.asker, said_as=row.said_as,
        source=DraftRoom(row.source_platform, row.source_conversation_id),
        room=DraftRoom(row.platform, row.conversation_id), text=row.body, made_at=row.made_at,
        open_until=row.open_until, state=row.state, reason=row.reason,
        approval_id=row.approval_id, approved_at=row.approved_at, claimed_at=row.claimed_at,
        settled_at=row.settled_at, message=row.message_id)


async def _change(
    conn: AsyncConnection, *where: sa.ColumnElement[bool], **values: Any,
) -> tuple[Draft, ...]:
    """Update the rows that still match, and tell each asker."""
    rows = (await conn.execute(
        sa.update(DRAFTS).where(*where).values(**values).returning(DRAFTS))).all()
    for asker in sorted({row.asker for row in rows}):
        await publish(conn, draft_change(asker))
    return tuple(map(_draft, rows))


class SqlDrafts:
    """The `Drafts` port, and what the running Nora adds: making one and saying it."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def _one(self, *where: sa.ColumnElement[bool]) -> Draft | None:
        async with self._engine.connect() as conn:
            row = (await conn.execute(sa.select(DRAFTS).where(*where))).first()
        return None if row is None else _draft(row)

    async def page(
        self, askers: frozenset[str], *, before: tuple[datetime, UUID] | None, limit: int,
    ) -> tuple[Draft, ...]:
        query = sa.select(DRAFTS).where(_D.asker.in_(sorted(askers)))
        if before is not None:
            query = query.where(sa.tuple_(_D.made_at, _D.id) < sa.tuple_(
                sa.literal(before[0], _D.made_at.type), sa.literal(before[1], _D.id.type)))
        query = query.order_by(_D.made_at.desc(), _D.id.desc()).limit(limit)
        async with self._engine.connect() as conn:
            return tuple(_draft(row) for row in (await conn.execute(query)).all())

    async def find(self, askers: frozenset[str], draft_id: UUID) -> Draft | None:
        return await self._one(_D.asker.in_(sorted(askers)), _D.id == draft_id)

    async def approved_by(self, askers: frozenset[str], approval_id: UUID) -> Draft | None:
        return await self._one(_D.asker.in_(sorted(askers)), _D.approval_id == approval_id)

    async def add(self, new: NewDraft, *, now: datetime) -> Draft:
        """Store a draft. It replaces the one still waiting that the same person asked for in
        the same place for the same room."""
        room = {
            "asker": new.asker, "source_platform": new.source.platform,
            "source_conversation_id": new.source.conversation_id,
            "platform": new.room.platform, "conversation_id": new.room.conversation_id}
        async with self._engine.begin() as conn:
            await _change(conn, _D.state == "waiting",
                          *(_D[name] == value for name, value in room.items()),
                          state="lapsed", reason="replaced", settled_at=now)
            row = (await conn.execute(sa.insert(DRAFTS).values(
                id=uuid4(), said_as=new.said_as, body=new.text, message_id=new.message, made_at=now,
                open_until=now + WAITS_FOR, **room).returning(DRAFTS))).one()
            await publish(conn, draft_change(new.asker))
        return _draft(row)

    async def approve(
        self, askers: frozenset[str], draft_id: UUID, *, approval_id: UUID, now: datetime,
    ) -> Draft | None:
        async with self._engine.begin() as conn:
            taken = await _change(
                conn, _D.id == draft_id, _D.asker.in_(sorted(askers)), _D.state == "waiting",
                _D.open_until > now, state="approved", approval_id=approval_id, approved_at=now)
        return taken[0] if taken else None

    async def owed(self, *, now: datetime, limit: int) -> tuple[Draft, ...]:
        """The approved drafts to say, oldest first, once those that waited too long are ended:
        one never claimed was not said, one claimed and never settled may have been. Ending one
        tells its asker, as any change does."""
        async with self._engine.begin() as conn:
            await _change(conn, _D.state == "waiting", _D.open_until <= now,
                          state="lapsed", reason="expired", settled_at=now)
            await _change(conn, _D.state == "approved", _D.approved_at <= now - SENDS_WITHIN,
                          state="refused", reason="unreachable", settled_at=now)
            await _change(conn, _D.state == "sending", _D.claimed_at <= now - SEND_LOST_AFTER,
                          state="uncertain", settled_at=now)
            rows = (await conn.execute(
                sa.select(DRAFTS).where(_D.state == "approved")
                .order_by(_D.approved_at, _D.id).limit(limit))).all()
        return tuple(map(_draft, rows))

    async def claim(self, draft_id: UUID, *, now: datetime) -> bool:
        """Take an approved draft for the one send it is allowed; False when it is not to be
        sent any more."""
        async with self._engine.begin() as conn:
            return bool(await _change(
                conn, _D.id == draft_id, _D.state == "approved",
                _D.approved_at > now - SENDS_WITHIN, state="sending", claimed_at=now))

    async def settle(
        self, draft_id: UUID, state: StoredState, reason: DraftReason | None = None, *,
        now: datetime,
    ) -> None:
        """Record how an approved draft ended; what has already ended stays as it is."""
        async with self._engine.begin() as conn:
            await _change(conn, _D.id == draft_id, _D.state.in_(("approved", "sending")),
                          state=state, reason=reason, settled_at=now)
