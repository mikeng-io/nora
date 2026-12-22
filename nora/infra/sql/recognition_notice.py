"""Who was told about recognition, in Postgres: an attempt is stored before its message, linked to
that message in one transaction, and settled from the bridge's action ledger, so a restart in the
middle of a send neither forgets it nor repeats it. Nothing here logs a person or a room."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.recognition import NoticeAttempt, NoticeEvidence
from nora.infra.sql.schema import BRIDGE_ACTION
from nora.infra.sql.schema_recognition import RECOGNITION_NOTICE

_N = RECOGNITION_NOTICE.c
_A = BRIDGE_ACTION.c


class SqlRecognitionNotice:
    """The `RecognitionNotice` port over the record, and the notifier's own store."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def told(self, person_ids: tuple[str, ...]) -> Mapping[str, datetime]:
        """See `RecognitionNotice.told`."""
        async with self._engine.connect() as conn:
            rows = await conn.execute(
                sa.select(_N.unit, sa.func.min(_N.told_at).label("at"))
                .where(_N.state == "told",
                       _N.viewers.overlap(sa.cast(list(person_ids), pg.ARRAY(sa.Text))))
                .group_by(_N.unit)
            )
            return {row.unit: row.at for row in rows}

    async def attempted_since(self, platform: str, conversation_id: str, since: datetime) -> bool:
        """Whether any notice to this room was attempted after `since`, whatever became of it."""
        async with self._engine.connect() as conn:
            return bool(await conn.scalar(sa.select(sa.exists().where(
                _N.platform == platform, _N.conversation_id == conversation_id,
                _N.read_at > since,
            ))))

    async def begin_attempt(self, attempt: NoticeAttempt) -> None:
        """Store the attempt before its message is sent."""
        async with self._engine.begin() as conn:
            await conn.execute(sa.insert(RECOGNITION_NOTICE).values(
                id=attempt.id, unit=attempt.unit, platform=attempt.platform,
                conversation_id=attempt.conversation_id, viewers=list(attempt.viewers),
                read_at=attempt.read_at,
            ))

    async def open_attempts(self) -> tuple[NoticeAttempt, ...]:
        """Every attempt whose outcome is not known yet, oldest first."""
        async with self._engine.connect() as conn:
            rows = (await conn.execute(
                sa.select(RECOGNITION_NOTICE).where(_N.state == "open").order_by(_N.read_at)
            )).all()
        return tuple(NoticeAttempt(
            r.id, r.unit, r.platform, r.conversation_id, tuple(r.viewers), r.read_at,
        ) for r in rows)

    async def link_line(
        self, conn: AsyncConnection, attempt: NoticeAttempt, message_id: int,
    ) -> None:
        """Name the outbound line of the attempt, in the transaction that stores that line."""
        await conn.execute(sa.update(RECOGNITION_NOTICE).where(
            _N.id == attempt.id).values(message_id=message_id))

    async def evidence(self, attempt: NoticeAttempt) -> NoticeEvidence:
        """What the attempt's line became, by the identity the bridge recorded it under."""
        sent_at = sa.func.coalesce(
            sa.func.to_timestamp(_A.platform_ms / 1000.0), _A.completed_at)
        async with self._engine.connect() as conn:
            row = (await conn.execute(
                sa.select(_N.message_id, _A.state, sent_at.label("at"))
                .select_from(RECOGNITION_NOTICE.outerjoin(BRIDGE_ACTION, sa.and_(
                    _A.owner_kind == "live_invocation", _A.op == "send",
                    _A.owner_id == sa.cast(_N.message_id, sa.Text),
                )))
                .where(_N.id == attempt.id)
            )).one()
        return NoticeEvidence(row.message_id, row.state, row.at)

    async def settle(self, attempt_id: UUID, *, told_at: datetime | None) -> None:
        """Close an open attempt: its viewers were told at `told_at`, or None, it never left."""
        async with self._engine.begin() as conn:
            await conn.execute(
                sa.update(RECOGNITION_NOTICE)
                .where(_N.id == attempt_id, _N.state == "open")
                .values(
                    state="not_sent" if told_at is None else "told",
                    told_at=None if told_at is None
                    else sa.func.greatest(_N.read_at, told_at),
                )
            )
