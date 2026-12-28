"""The files people sent, read from the message record in Postgres. Every read names the platform
and the room, or the owner of a direct one. It takes no lock."""

from __future__ import annotations

from collections.abc import Collection
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.gallery_notices import text_array
from nora.infra.sql.schema import MESSAGES
from nora.infra.sql.sent_media import (
    BLOB,
    CARRIED,
    LISTED,
    POSITION,
    is_a_file,
    is_readable,
    newest_edit,
    readable_messages,
)
from nora.media.domain.attachments import (
    FileKey,
    FilePage,
    FilePlace,
    FileScope,
    Room,
    SentFile,
)
from nora.media.domain.carried import still_carried

_M = MESSAGES.c
#: How a message is registered: under this, and a digest.
_ITEM = "item:"
#: From its sixth use on a connection Postgres would plan for any reader, and read every message.
OWN_PLAN = sa.text("SET LOCAL plan_cache_mode = force_custom_plan")


_ORDER = (_M.ts.desc(), _M.graph_id, POSITION)


def _files(kind: sa.ColumnElement[bool], *which: sa.ColumnElement[bool]) -> sa.Select[Any]:
    """One row for each file of `kind` of these messages, and for each that is unreadable."""
    readable = is_readable()
    return sa.select(
        _M.id, _M.graph_id, _M.unit, _M.platform, _M.conversation_id, _M.conversation_type, _M.ts,
        _M.person_id, BLOB, POSITION, sa.func.jsonb_array_length(LISTED).label("held"),
        readable.label("readable"), _M.raw_json.label("original"), newest_edit().label("edit"),
    ).select_from(MESSAGES.join(CARRIED, sa.true())).where(
        *readable_messages(), sa.or_(kind, ~readable), *which)


def admitted(
    scope: FileScope, kind: sa.ColumnElement[bool], limit: int, *which: sa.ColumnElement[bool],
) -> sa.Select[Any]:
    """The first `limit` rows of `kind` that `scope` admits, in the order of a page."""
    # The first of each room and of each owner, each along its own index, then the first of those.
    rooms = sorted((r.platform, r.conversation_id, r.unit) for r in scope.rooms)
    room = sa.func.unnest(*(text_array([r[i] for r in rooms]) for i in range(3))).table_valued(
        "platform", "conversation_id", "unit").render_derived(name="room")
    owner = sa.func.unnest(text_array(sorted(scope.owners))).table_valued(
        "id").render_derived(name="owner")
    parts = []
    for source, admits in (
        (room, (_M.conversation_type == "group", _M.platform == room.c.platform,
                _M.conversation_id == room.c.conversation_id, _M.unit == room.c.unit,
                *((_M.graph_id != sa.all_(text_array(sorted(scope.closed))),)
                  if scope.closed else ()))),
        (owner, (_M.conversation_type == "dm", _M.direct_owner == owner.c.id,
                 _M.unit == sa.any_(text_array(sorted(scope.direct_units))))),
    ):
        first = _files(kind, *admits, *which).order_by(*_ORDER).limit(limit).lateral()
        parts.append(sa.select(first).select_from(source.join(first, sa.true())))
    found = sa.union_all(*parts).subquery("found")
    return sa.select(found).order_by(
        found.c.ts.desc(), found.c.graph_id, found.c.position).limit(limit)


def after_place(after: FilePlace) -> tuple[sa.ColumnElement[bool], ...]:
    """What comes after the last row of a page."""
    return (_M.ts <= after.sent_ms, sa.or_(
        _M.ts < after.sent_ms,
        sa.tuple_(_M.graph_id, POSITION) > sa.tuple_(
            sa.literal(_ITEM + after.key.message), sa.literal(after.key.position))))


def the_file(key: FileKey) -> tuple[sa.ColumnElement[bool], ...]:
    return _M.graph_id == _ITEM + key.message, sa.literal(key.position) == POSITION


def of_these(messages: Collection[str]) -> sa.ColumnElement[bool]:
    """The files of these messages, each named as in a `FileKey`."""
    return _M.graph_id == sa.any_(text_array(sorted(_ITEM + one for one in messages)))


def unowned(scope: FileScope, kind: sa.ColumnElement[bool]) -> sa.Select[Any]:
    """One file the person sent in a direct room that nobody is recorded to hold, if any."""
    return _files(
        kind, _M.conversation_type == "dm", _M.unit.in_(sorted(scope.direct_units)),
        _M.direct_owner.is_(None), _M.person_id.in_(sorted(scope.owners))).limit(1)


def _key(row: Any) -> FileKey:
    return FileKey(row.graph_id.removeprefix(_ITEM), row.position)


def place_of(row: Any) -> FilePlace:
    return FilePlace(row.unit, row.ts, _key(row))


def told_file(row: Any) -> tuple[SentFile | None, bool]:
    """The file of one row, or None when it is not to be shown; and whether that is settled."""
    if not row.readable:
        return None, False
    if row.edit is not None:
        kept = still_carried(row.platform, row.original, row.edit,
                             held=row.held, position=row.position)
        if not kept:
            return None, kept is not None
    blob, group = row.blob, row.conversation_type == "group"
    name = blob.get("filename")
    try:
        return SentFile(
            key=_key(row), row=row.id, sent_at=datetime.fromtimestamp(row.ts / 1000, tz=UTC),
            sender=row.person_id,
            room=Room(row.platform, row.conversation_id, row.unit) if group else None,
            sha256=blob["sha256"], media_type=str(blob.get("media_type") or ""),
            size=int(blob.get("size") or 0), name=name if isinstance(name, str) else None,
        ), True
    except (OverflowError, TypeError, ValueError, OSError):  # A size or a clock that is none.
        return None, False


class SqlAttachments:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def page(self, scope: FileScope, *, after: FilePlace | None, limit: int) -> FilePage:
        async with self._engine.connect() as conn:
            await conn.execute(OWN_PLAN)
            rows = (await conn.execute(admitted(
                scope, is_a_file(), limit + 1, *(after_place(after) if after else ())))).all()
            missing = (await conn.execute(unowned(scope, is_a_file()))).first() is not None
        last = rows[limit - 1] if len(rows) > limit else None
        told = [told_file(row) for row in rows[:limit]]
        return FilePage(
            tuple(file for file, _ in told if file is not None),
            place_of(last) if last is not None else None,
            not missing and all(settled for _, settled in told))

    async def file(self, scope: FileScope, key: FileKey) -> SentFile | None:
        async with self._engine.connect() as conn:
            await conn.execute(OWN_PLAN)
            row = (await conn.execute(admitted(
                scope, is_a_file(), 1, *the_file(key)))).one_or_none()
        return None if row is None else told_file(row)[0]
