"""The files people sent, read from the message record in Postgres. Every read names the platform
and the room, or the owner of a direct one. It takes no lock."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.media import PICTURE_ENDINGS
from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.gallery_notices import text_array
from nora.infra.sql.graph_revocations import graph_visible, visible_media
from nora.infra.sql.schema import MESSAGE_DELETE, MESSAGE_EDIT, MESSAGES
from nora.infra.sql.vanishing import vanishes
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
_OWN_PLAN = sa.text("SET LOCAL plan_cache_mode = force_custom_plan")


def _listed() -> Any:
    """What a message carried; one empty place when the stored text cannot be read."""
    stored = sa.case((sa.func.pg_input_is_valid(_M.media_json, "jsonb"),
                      sa.cast(_M.media_json, JSONB)))
    return sa.case((sa.func.jsonb_typeof(stored) == "array", stored),
                   else_=sa.text("'[null]'::jsonb"))


_LISTED = _listed()
_CARRIED = sa.func.jsonb_array_elements(_LISTED).table_valued(
    sa.column("blob", JSONB), with_ordinality="position").render_derived()
_BLOB = _CARRIED.c.blob
_POSITION: sa.ColumnElement[int] = _CARRIED.c.position
_DIGEST = _BLOB["sha256"].astext
_ORDER = (_M.ts.desc(), _M.graph_id, _POSITION)


def _is_a_file() -> sa.ColumnElement[bool]:
    """`nora.domain.media.is_sent_file`, asked of a stored row."""
    essence = sa.func.split_part(sa.func.coalesce(_BLOB.op("->>")("media_type"), ""), ";", 1)
    mime = sa.func.lower(sa.func.btrim(essence))
    name = sa.func.lower(sa.func.btrim(sa.func.coalesce(_BLOB.op("->>")("filename"), "")))
    return sa.and_(
        sa.or_(mime == "image/svg+xml", ~mime.op("~")("^(image|video)/")),
        ~name.op("~")(rf"\.({'|'.join(PICTURE_ENDINGS)})$"),
    )


def _readable() -> list[sa.ColumnElement[bool]]:
    """What a person's message and its file must be for anybody at all to be shown them."""
    r, d = REGISTRY.c, MESSAGE_DELETE.c
    return [
        _M.is_nora == 0, _M.media_json.is_not(None), _M.media_json != "", _M.hidden_at.is_(None),
        _M.state == "live", _M.exposure == "external", vanishes(_M.raw_json).is_not(True),
        graph_visible(MESSAGES),
        sa.exists().where(r.unit == _M.unit, r.id == _M.graph_id, r.state != "tombstoned"),
        ~sa.exists().where(d.message_id == _M.id, graph_visible(MESSAGE_DELETE, unit=_M.unit)),
        visible_media(_DIGEST, unit=_M.unit),
    ]


def _files(*which: sa.ColumnElement[bool]) -> sa.Select[Any]:
    """One row for each file of the messages `which` selects, and for each that is unreadable."""
    e = MESSAGE_EDIT.c
    # The newest by arrival, and also one that was itself forgotten: what it took off stays off.
    edit = sa.select(sa.func.coalesce(e.raw_json, "null")).where(
        e.message_id == _M.id).order_by(e.id.desc()).limit(1).correlate(MESSAGES).scalar_subquery()
    readable = sa.func.coalesce(_DIGEST.regexp_match("^[0-9a-f]{64}$"), sa.false())
    return sa.select(
        _M.graph_id, _M.unit, _M.platform, _M.conversation_id, _M.conversation_type, _M.ts,
        _M.person_id, _BLOB, _POSITION, sa.func.jsonb_array_length(_LISTED).label("held"),
        sa.and_(readable, vanishes(_M.raw_json).is_not(None)).label("readable"),
        _M.raw_json.label("original"), edit.label("edit"),
    ).select_from(MESSAGES.join(_CARRIED, sa.true())).where(
        *_readable(), sa.or_(_is_a_file(), ~readable), *which)


def _admitted(scope: FileScope, limit: int, *which: sa.ColumnElement[bool]) -> sa.Select[Any]:
    """The first `limit` rows that `scope` admits."""
    # The first of each room and of each owner, each along its own index, then the first of those.
    rooms = sorted((r.platform, r.conversation_id, r.unit) for r in scope.rooms)
    room = sa.func.unnest(*(text_array([r[i] for r in rooms]) for i in range(3))).table_valued(
        "platform", "conversation_id", "unit").render_derived(name="room")
    owner = sa.func.unnest(text_array(sorted(scope.owners))).table_valued(
        "id").render_derived(name="owner")
    parts = []
    for source, admits in (
        (room, (_M.conversation_type == "group", _M.platform == room.c.platform,
                _M.conversation_id == room.c.conversation_id, _M.unit == room.c.unit)),
        (owner, (_M.conversation_type == "dm", _M.direct_owner == owner.c.id,
                 _M.unit == sa.any_(text_array(sorted(scope.direct_units))))),
    ):
        first = _files(*admits, *which).order_by(*_ORDER).limit(limit).lateral()
        parts.append(sa.select(first).select_from(source.join(first, sa.true())))
    found = sa.union_all(*parts).subquery("found")
    return sa.select(found).order_by(
        found.c.ts.desc(), found.c.graph_id, found.c.position).limit(limit)


def _key(row: Any) -> FileKey:
    return FileKey(row.graph_id.removeprefix(_ITEM), row.position)


def _file(row: Any) -> tuple[SentFile | None, bool]:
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
            key=_key(row), sent_at=datetime.fromtimestamp(row.ts / 1000, tz=UTC),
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
        which: tuple[sa.ColumnElement[bool], ...] = ()
        if after is not None:
            which = (_M.ts <= after.sent_ms, sa.or_(
                _M.ts < after.sent_ms,
                sa.tuple_(_M.graph_id, _POSITION) > sa.tuple_(
                    sa.literal(_ITEM + after.key.message), sa.literal(after.key.position))))
        unowned = _files(
            _M.conversation_type == "dm", _M.unit.in_(sorted(scope.direct_units)),
            _M.direct_owner.is_(None), _M.person_id.in_(sorted(scope.owners)))
        async with self._engine.connect() as conn:
            await conn.execute(_OWN_PLAN)
            rows = (await conn.execute(_admitted(scope, limit + 1, *which))).all()
            missing = (await conn.execute(unowned.limit(1))).first() is not None
        last = rows[limit - 1] if len(rows) > limit else None
        told = [_file(row) for row in rows[:limit]]
        return FilePage(
            tuple(file for file, _ in told if file is not None),
            FilePlace(last.unit, last.ts, _key(last)) if last is not None else None,
            not missing and all(settled for _, settled in told))

    async def file(self, scope: FileScope, key: FileKey) -> SentFile | None:
        async with self._engine.connect() as conn:
            await conn.execute(_OWN_PLAN)
            row = (await conn.execute(_admitted(
                scope, 1, _M.graph_id == _ITEM + key.message,
                sa.literal(key.position) == _POSITION))).one_or_none()
        return None if row is None else _file(row)[0]
