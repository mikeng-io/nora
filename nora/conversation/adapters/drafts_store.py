"""Drafts in Postgres. Every change is one guarded update of one row, so an approval, a newer
draft and a send that race are settled by the row itself, and its notice commits with it."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.conversation.domain.drafts import (
    KEPT_FOR,
    SEND_LOST_AFTER,
    SENDS_WITHIN,
    WAITS_FOR,
    Draft,
    DraftReason,
    DraftRoom,
    NewDraft,
    StoredState,
    same_words,
)
from nora.domain.changes import draft_change
from nora.infra.sql.changes import publish
from nora.infra.sql.graph_revocations import visible_message_parent
from nora.infra.sql.schema import MESSAGES
from nora.infra.sql.schema_drafts import DRAFTS

_D = DRAFTS.c


def _stands() -> sa.ColumnElement[bool]:
    """A waiting draft rests on the message that asked for it: without that, it is not there."""
    return sa.or_(
        _D.state != "waiting", _D.message_id.is_(None),
        sa.exists().where(MESSAGES.c.id == _D.message_id, visible_message_parent()))


def _draft(row: Any) -> Draft:
    return Draft(
        id=row.id, asker=row.asker, said_as=row.said_as,
        source=DraftRoom(row.source_platform, row.source_conversation_id),
        room=DraftRoom(row.platform, row.conversation_id), text=row.body, made_at=row.made_at,
        open_until=row.open_until, state=row.state, reason=row.reason,
        approval_id=row.approval_id, approved_at=row.approved_at, claimed_at=row.claimed_at,
        settled_at=row.settled_at, message=row.message_id, sources=row.sources)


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
            row = (await conn.execute(sa.select(DRAFTS).where(*where, _stands()))).first()
        return None if row is None else _draft(row)

    async def page(
        self, askers: frozenset[str], *, before: tuple[datetime, UUID] | None, limit: int,
        within: frozenset[tuple[str, str]] | None = None,
    ) -> tuple[Draft, ...]:
        query = sa.select(DRAFTS).where(_D.asker.in_(sorted(askers)), _stands())
        if within is not None:
            rooms = sorted(within)
            query = query.where(
                sa.tuple_(_D.source_platform, _D.source_conversation_id).in_(rooms),
                sa.tuple_(_D.platform, _D.conversation_id).in_(rooms))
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
        """Store a draft. It replaces the one still waiting that the same person asked for the
        same room, wherever they asked; made at once, they take turns and the last one waits."""
        room = {
            "asker": new.asker, "source_platform": new.source.platform,
            "source_conversation_id": new.source.conversation_id,
            "platform": new.room.platform, "conversation_id": new.room.conversation_id}
        async with self._engine.begin() as conn:
            await conn.execute(sa.select(sa.func.pg_advisory_xact_lock(sa.func.hashtextextended(
                f"draft:{new.asker}:{new.room.platform}:{new.room.conversation_id}", 0))))
            before = (_D.state == "waiting", _D.asker == new.asker,
                      _D.platform == new.room.platform,
                      _D.conversation_id == new.room.conversation_id)
            await _change(conn, *before, _D.open_until <= now,
                          state="lapsed", reason="expired", settled_at=now)
            await _change(conn, *before, state="lapsed", reason="replaced", settled_at=now)
            row = (await conn.execute(sa.insert(DRAFTS).values(
                id=uuid4(), said_as=new.said_as, body=new.text, message_id=new.message, made_at=now,
                open_until=now + WAITS_FOR, sources=new.sources, **room).returning(DRAFTS))).one()
            await publish(conn, draft_change(new.asker))
        return _draft(row)

    async def approve(
        self, askers: frozenset[str], draft_id: UUID, *, approval_id: UUID, now: datetime,
    ) -> Draft | None:
        async with self._engine.begin() as conn:
            taken = await _change(
                conn, _D.id == draft_id, _D.asker.in_(sorted(askers)), _D.state == "waiting",
                _D.open_until > now, _stands(),
                state="approved", approval_id=approval_id, approved_at=now)
        return taken[0] if taken else None

    async def said(
        self, askers: frozenset[str], platform: str, conversation_id: str, text: str, *,
        known: bool = True, now: datetime | None = None,
    ) -> None:
        """`text` went to a room for one of `askers` another way, or may have when that is not
        `known`. Their draft of the same words that has not left ends with it, so that they are
        not said twice."""
        now = now or datetime.now(UTC)
        here = (_D.asker.in_(sorted(askers)), _D.platform == platform,
                _D.conversation_id == conversation_id)
        async with self._engine.begin() as conn:
            open_ = (await conn.execute(sa.select(_D.id, _D.body).where(
                *here, _D.state.in_(("waiting", "approved"))).with_for_update())).all()
            these = _D.id.in_([row.id for row in open_ if same_words(row.body, text)])
            if not known:
                await _change(conn, these, state="uncertain", claimed_at=now, settled_at=now)
                return
            await _change(conn, these, _D.state == "waiting",
                          state="lapsed", reason="said", settled_at=now)
            await _change(conn, these, _D.state == "approved",
                          state="sent", claimed_at=now, settled_at=now)

    async def prune_ended(self, *, now: datetime | None = None) -> int:
        """Remove the drafts that ended longer than `KEPT_FOR` ago."""
        ended = sa.func.coalesce(_D.settled_at, _D.claimed_at, _D.approved_at, _D.open_until)
        return await self._remove(ended <= (now or datetime.now(UTC)) - KEPT_FOR)

    async def _remove(self, *where: sa.ColumnElement[bool]) -> int:
        async with self._engine.begin() as conn:
            askers = list(await conn.scalars(
                sa.delete(DRAFTS).where(*where).returning(_D.asker)))
            for asker in sorted(set(askers)):
                await publish(conn, draft_change(asker))
        return len(askers)

    async def owed(self, *, now: datetime) -> tuple[Draft, ...]:
        """The approved drafts to say, oldest first, once those that waited too long are ended:
        one never claimed was not said, one claimed and never settled may have been. One whose
        asking is forgotten is removed. Each tells its asker, as any change does."""
        await self._remove(_D.state == "waiting", ~_stands())
        async with self._engine.begin() as conn:
            await _change(conn, _D.state == "waiting", _D.open_until <= now,
                          state="lapsed", reason="expired", settled_at=now)
            await _change(conn, _D.state == "approved", _D.approved_at <= now - SENDS_WITHIN,
                          state="refused", reason="unreachable", settled_at=now)
            await _change(conn, _D.state == "sending", _D.claimed_at <= now - SEND_LOST_AFTER,
                          state="uncertain", settled_at=now)
            rows = (await conn.execute(
                sa.select(DRAFTS).where(_D.state == "approved")
                .order_by(_D.approved_at, _D.id))).all()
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
