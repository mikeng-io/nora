"""The pictures and videos people sent, read from the message record as their other files are, with
what their small copies are. It takes no lock."""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.schema import MEDIA_OBJECTS, MESSAGES
from nora.infra.sql.schema_gallery import SMALL_COPY
from nora.infra.sql.sent_media import is_a_picture
from nora.media.adapters.attachment_store import (
    OWN_PLAN,
    admitted,
    after_place,
    of_these,
    place_of,
    the_file,
    told_file,
    unowned,
)
from nora.media.domain.attachments import FileKey, FilePlace, FileScope
from nora.media.domain.gallery import SmallCopy
from nora.media.domain.sent_media import RoomMedium, SentMediaPage, ms_from

_M = MESSAGES.c
_S = SMALL_COPY.c


def _with_copy(rows: sa.Select[Any], *, texts: bool) -> sa.Select[Any]:
    """The rows of a page with what their small copies are, and with `texts` their readings."""
    found = rows.subquery("page")
    digest = found.c.blob["sha256"].astext
    o = MEDIA_OBJECTS
    reading = sa.select(sa.func.nora_media_reading_of(
        sa.func.to_jsonb(o.table_valued()), type_=JSONB)).where(
            o.c.sha256 == digest).scalar_subquery()
    return sa.select(
        found, _S.state.label("copy_state"), _S.small_sha256, _S.width, _S.height,
        _S.original_width, _S.original_height, _S.seconds,
        (reading if texts else sa.null()).label("reading"),
    ).select_from(found.outerjoin(SMALL_COPY, _S.original_sha256 == digest)).order_by(
        found.c.ts.desc(), found.c.graph_id, found.c.position)


def _measure(blob: dict[str, Any], side: str) -> int | None:
    said = blob.get(side)
    return said if type(said) is int and said > 0 else None


def _medium(row: Any) -> tuple[RoomMedium | None, bool]:
    """The picture of one row, or None when it is not to be shown; and whether that is settled."""
    file, settled = told_file(row)
    if file is None:
        return None, settled
    reading = row.reading or {}
    return RoomMedium(
        file, place_of(row),
        small=SmallCopy(row.small_sha256, row.width, row.height)
        if row.copy_state == "kept" else None,
        width=row.original_width or _measure(row.blob, "width"),
        height=row.original_height or _measure(row.blob, "height"), seconds=row.seconds,
        reading=reading.get("description") or reading.get("title") or None), True


class SqlSentMedia:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def page(
        self, scope: FileScope, *, after: FilePlace | None, limit: int,
        since: datetime | None = None, until: datetime | None = None, texts: bool = False,
    ) -> SentMediaPage:
        which = [*(after_place(after) if after is not None else ())]
        if since is not None:
            which.append(_M.ts >= ms_from(since))
        if until is not None:
            which.append(_M.ts < ms_from(until))
        async with self._engine.connect() as conn:
            await conn.execute(OWN_PLAN)
            rows = (await conn.execute(_with_copy(
                admitted(scope, is_a_picture(), limit + 1, *which), texts=texts))).all()
            missing = (await conn.execute(unowned(scope, is_a_picture()))).first() is not None
        told = [_medium(row) for row in rows[:limit]]
        return SentMediaPage(
            tuple(medium for medium, _ in told if medium is not None),
            place_of(rows[limit - 1]) if len(rows) > limit else None,
            not missing and all(settled for _, settled in told))

    async def of_messages(
        self, scope: FileScope, messages: Collection[str], limit: int,
    ) -> SentMediaPage:
        async with self._engine.connect() as conn:
            await conn.execute(OWN_PLAN)
            rows = (await conn.execute(_with_copy(admitted(
                scope, is_a_picture(), limit, of_these(messages)), texts=False))).all()
        told = [_medium(row) for row in rows]
        return SentMediaPage(tuple(medium for medium, _ in told if medium is not None), None,
                             len(rows) < limit and all(settled for _, settled in told))

    async def medium(self, scope: FileScope, key: FileKey) -> RoomMedium | None:
        async with self._engine.connect() as conn:
            await conn.execute(OWN_PLAN)
            row = (await conn.execute(_with_copy(admitted(
                scope, is_a_picture(), 1, *the_file(key)), texts=True))).one_or_none()
        return None if row is None else _medium(row)[0]
