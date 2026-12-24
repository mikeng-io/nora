"""Append exports and restrict reads in SQL to authorized rooms so callers cannot accidentally
disclose other rooms' files.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.engine import Row
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.changes import export_change
from nora.domain.computer_exports import (
    SHARED_DESTINATIONS,
    ComputerExport,
    SharedPage,
    normalise_export,
)
from nora.domain.documents import RoomKey, normalize_query
from nora.infra.sql.changes import publish
from nora.infra.sql.schema import COMPUTER_EXPORTS

_E = COMPUTER_EXPORTS
# Bounded here as well as by the caller: an unbounded OFFSET is a DataError.
_MAX_LIMIT = 1_000
_MAX_OFFSET = 2**31 - 1

_FIELDS = (
    "id", "created_at", "platform", "conversation_id", "scope", "path", "destination",
    "sha256", "size_bytes", "media_type", "title", "tag_id", "operation_id",
    "artifact_id", "url", "revised", "blob_key", "session_id",
)


def _row_to_export(r: Row[*tuple[Any, ...]]) -> ComputerExport:
    return normalise_export(ComputerExport(**{f: getattr(r, f) for f in _FIELDS}))


def _shared(rooms: frozenset[RoomKey]) -> sa.ColumnElement[bool]:
    """Exclude private keeps and match no rows for an empty room list."""
    return sa.and_(
        _E.c.destination.in_(SHARED_DESTINATIONS),
        sa.tuple_(_E.c.platform, _E.c.conversation_id).in_(sorted(rooms)),
    )


def _latest(*where: sa.ColumnElement[bool]) -> sa.Subquery:
    """Rank 1 is each link's newest revision and each attachment, among `where`'s rows only."""
    rank = sa.func.row_number().over(
        partition_by=sa.func.coalesce(_E.c.artifact_id, sa.cast(_E.c.id, sa.Text)),
        order_by=(_E.c.created_at.desc(), _E.c.id.desc()),
    ).label("rank")
    return sa.select(_E, rank).where(*where).subquery()


class SqlComputerExportStore:
    """Satisfies `nora.domain.computer_exports.ComputerExportStore`."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def record(self, export: ComputerExport) -> None:
        row = normalise_export(export)
        async with self._engine.begin() as conn:
            await conn.execute(
                sa.insert(COMPUTER_EXPORTS).values(**{f: getattr(row, f) for f in _FIELDS})
            )
            if row.destination in SHARED_DESTINATIONS:
                await publish(conn, export_change(row.platform, row.conversation_id))

    async def for_artifact(self, *, artifact_id: str) -> ComputerExport | None:
        stmt = (
            sa.select(COMPUTER_EXPORTS)
            .where(COMPUTER_EXPORTS.c.artifact_id == artifact_id)
            .order_by(COMPUTER_EXPORTS.c.created_at, COMPUTER_EXPORTS.c.id)
            .limit(1)
        )
        async with self._engine.connect() as conn:
            row = (await conn.execute(stmt)).first()
        return None if row is None else _row_to_export(row)

    async def list_shared(
        self, *, rooms: frozenset[RoomKey], limit: int, offset: int, query: str = "",
    ) -> SharedPage:
        if not rooms:
            return SharedPage(items=(), total=0)
        latest = _latest(_shared(rooms))
        where = latest.c.rank == 1
        needle = normalize_query(query)
        if needle:
            where = sa.and_(where, latest.c.title.icontains(needle, autoescape=True))
        limit = min(max(limit, 0), _MAX_LIMIT)
        offset = min(max(offset, 0), _MAX_OFFSET)
        count = sa.select(sa.func.count()).select_from(latest).where(where)
        page = (
            sa.select(*(latest.c[f] for f in _FIELDS))
            .where(where)
            .order_by(latest.c.created_at.desc(), latest.c.id)
            .limit(limit)
            .offset(offset)
        )
        async with self._engine.connect() as conn:
            total = (await conn.execute(count)).scalar_one()
            rows = (await conn.execute(page)).all() if limit > 0 else []
        return SharedPage(items=tuple(_row_to_export(r) for r in rows), total=int(total))

    async def page_shared(
        self,
        *,
        rooms: frozenset[RoomKey],
        limit: int,
        as_of: datetime,
        after: tuple[datetime, UUID] | None = None,
    ) -> tuple[ComputerExport, ...]:
        limit = min(max(limit, 0), _MAX_LIMIT)
        if not rooms or limit == 0:
            return ()
        latest = _latest(_shared(rooms), _E.c.created_at <= as_of)
        where = latest.c.rank == 1
        if after is not None:
            at, last_id = after
            where = sa.and_(where, sa.or_(
                latest.c.created_at < at,
                sa.and_(latest.c.created_at == at, latest.c.id > last_id),
            ))
        stmt = (
            sa.select(*(latest.c[f] for f in _FIELDS))
            .where(where)
            .order_by(latest.c.created_at.desc(), latest.c.id)
            .limit(limit)
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return tuple(_row_to_export(r) for r in rows)

    async def shared_link(
        self, *, artifact_id: str, rooms: frozenset[RoomKey],
    ) -> ComputerExport | None:
        if not rooms:
            return None
        stmt = (
            sa.select(_E)
            .where(_shared(rooms), _E.c.destination == "link", _E.c.artifact_id == artifact_id)
            .order_by(_E.c.created_at.desc(), _E.c.id.desc())
            .limit(1)
        )
        async with self._engine.connect() as conn:
            row = (await conn.execute(stmt)).first()
        return None if row is None else _row_to_export(row)

    async def shared_attachment(
        self, *, export_id: UUID, rooms: frozenset[RoomKey],
    ) -> ComputerExport | None:
        if not rooms:
            return None
        stmt = sa.select(_E).where(
            _shared(rooms), _E.c.destination == "chat", _E.c.id == export_id,
        )
        async with self._engine.connect() as conn:
            row = (await conn.execute(stmt)).first()
        return None if row is None else _row_to_export(row)
