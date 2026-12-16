"""`SqlMusicQueueStore` over SQLAlchemy Core. Shaped like `nora.infra.sql.reminders`: the
engine comes through `__init__`, every write is one statement inside
`async with self._engine.begin()`.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from typing import Any, TypeVar
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.engine import Row
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.music import QueuedTrack, ensure_utc
from nora.infra.sql.schema import MUSIC_QUEUE
from nora.memory import ActAuthority, EffectRecorder, Outcome

log = logging.getLogger("nora.music")
_T = TypeVar("_T")

# Postgres's own SQLSTATE for a unique-constraint violation — same constant
# `nora.infra.sql.reminders.SqlReminderStore.create` uses to translate its
# own `IntegrityError`.
_PG_UNIQUE_VIOLATION = "23505"

# Allow enough retries for concurrent enqueues but stop persistent corruption from retrying
# forever.
_MAX_ENQUEUE_ATTEMPTS = 20


def _row_to_track(row: Row[*tuple[Any, ...]]) -> QueuedTrack:
    return QueuedTrack(
        id=row.id, guild_id=row.guild_id, position=row.position, source=row.source,
        url=row.url, title=row.title, added_by_person_id=row.added_by_person_id,
        added_at=row.added_at,
    )


class SqlMusicQueueStore:
    """Satisfies `nora.domain.music.MusicQueueStore`."""

    def __init__(self, engine: AsyncEngine, *, effects: EffectRecorder | None = None) -> None:
        self._engine = engine
        self._effects = effects

    async def _write(self, guild_id: str, call: Callable[[], Awaitable[_T]]) -> _T:
        if self._effects is None:
            return await call()
        return await self._effects.invoke(
            "music.queue", f"music-queue:{guild_id}", str(uuid4()), ActAuthority(None),
            call, judge=lambda _: Outcome("done"),
        )

    async def enqueue(
        self,
        *,
        guild_id: str,
        source: str,
        url: str,
        title: str,
        added_by_person_id: str,
        added_at: datetime,
    ) -> QueuedTrack:
        return await self._write(guild_id, lambda: self._enqueue(
            guild_id=guild_id, source=source, url=url, title=title,
            added_by_person_id=added_by_person_id, added_at=added_at,
        ))

    async def _enqueue(
        self, *, guild_id: str, source: str, url: str, title: str,
        added_by_person_id: str, added_at: datetime,
    ) -> QueuedTrack:
        # Retry unique collisions because two READ COMMITTED inserts can compute the same
        # position even with an inline subquery.
        added_at_utc = ensure_utc(added_at, field="added_at")
        last_error: IntegrityError | None = None
        for _attempt in range(_MAX_ENQUEUE_ATTEMPTS):
            next_position = (
                sa.select(sa.func.coalesce(sa.func.max(MUSIC_QUEUE.c.position) + 1, 0))
                .where(MUSIC_QUEUE.c.guild_id == guild_id)
                .scalar_subquery()
            )
            stmt = (
                sa.insert(MUSIC_QUEUE)
                .values(
                    id=uuid4(),
                    guild_id=guild_id,
                    position=next_position,
                    source=source,
                    url=url,
                    title=title,
                    added_by_person_id=added_by_person_id,
                    added_at=added_at_utc,
                )
                .returning(*MUSIC_QUEUE.c)
            )
            try:
                async with self._engine.begin() as conn:
                    row = (await conn.execute(stmt)).one()
            except IntegrityError as exc:
                if getattr(exc.orig, "sqlstate", None) != _PG_UNIQUE_VIOLATION:
                    raise
                log.info(
                    "enqueue position collision for guild %s, retrying (attempt %d)",
                    guild_id, _attempt + 1,
                )
                last_error = exc
                continue
            return _row_to_track(row)
        if last_error is not None:
            raise last_error
        raise RuntimeError("unreachable: the loop above always sets last_error before exiting")

    async def pop_next(self, guild_id: str) -> QueuedTrack | None:
        return await self._write(guild_id, lambda: self._pop_next(guild_id))

    async def _pop_next(self, guild_id: str) -> QueuedTrack | None:
        # Select the head inside DELETE so a skip racing playback completion cannot return the
        # same track twice. No SKIP LOCKED: Nora runs one process.
        next_id = (
            sa.select(MUSIC_QUEUE.c.id)
            .where(MUSIC_QUEUE.c.guild_id == guild_id)
            .order_by(MUSIC_QUEUE.c.position.asc())
            .limit(1)
        )
        stmt = (
            sa.delete(MUSIC_QUEUE)
            .where(MUSIC_QUEUE.c.id.in_(next_id))
            .returning(*MUSIC_QUEUE.c)
        )
        async with self._engine.begin() as conn:
            row = (await conn.execute(stmt)).one_or_none()
        return None if row is None else _row_to_track(row)

    async def queue_for(self, guild_id: str) -> Sequence[QueuedTrack]:
        stmt = (
            sa.select(MUSIC_QUEUE)
            .where(MUSIC_QUEUE.c.guild_id == guild_id)
            .order_by(MUSIC_QUEUE.c.position.asc())
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return [_row_to_track(row) for row in rows]

    async def clear(self, guild_id: str) -> int:
        return await self._write(guild_id, lambda: self._clear(guild_id))

    async def _clear(self, guild_id: str) -> int:
        stmt = sa.delete(MUSIC_QUEUE).where(MUSIC_QUEUE.c.guild_id == guild_id)
        async with self._engine.begin() as conn:
            result = await conn.execute(stmt)
        return int(result.rowcount or 0)

    async def move_to_front(self, guild_id: str, *, position: int) -> QueuedTrack | None:
        return await self._write(guild_id, lambda: self._move_to_front(guild_id, position))

    async def _move_to_front(self, guild_id: str, position: int) -> QueuedTrack | None:
        # Shift all positions out of range before renumbering because PostgreSQL checks
        # uniqueness per row. Keep both phases atomic so readers never see temporary positions.
        shift = 1_000_000
        async with self._engine.begin() as conn:
            rows = (
                await conn.execute(
                    sa.select(MUSIC_QUEUE)
                    .where(MUSIC_QUEUE.c.guild_id == guild_id)
                    .order_by(MUSIC_QUEUE.c.position.asc())
                )
            ).all()
            tracks = [_row_to_track(row) for row in rows]
            if position < 1 or position > len(tracks):
                return None
            target = tracks[position - 1]
            if position == 1:
                return target
            reordered = [target] + [t for t in tracks if t.id != target.id]
            await conn.execute(
                sa.update(MUSIC_QUEUE)
                .where(MUSIC_QUEUE.c.guild_id == guild_id)
                .values(position=MUSIC_QUEUE.c.position + shift)
            )
            for new_position, track in enumerate(reordered):
                await conn.execute(
                    sa.update(MUSIC_QUEUE)
                    .where(MUSIC_QUEUE.c.id == track.id)
                    .values(position=new_position)
                )
        return QueuedTrack(
            id=target.id, guild_id=target.guild_id, position=0, source=target.source,
            url=target.url, title=target.title, added_by_person_id=target.added_by_person_id,
            added_at=target.added_at,
        )

    async def aclose(self) -> None:
        await self._engine.dispose()
