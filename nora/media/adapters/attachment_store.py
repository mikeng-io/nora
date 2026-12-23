"""The files people sent, read from the message record in Postgres. Every read names the platform
and the room, or the owner of a direct one. It takes no lock."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.lineage import PORTAL
from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.graph_revocations import graph_visible, visible_media
from nora.infra.sql.schema import BLOB_TOMBSTONE, MESSAGE_DELETE, MESSAGES
from nora.media.domain.attachments import (
    PICTURE_ENDINGS,
    FileKey,
    FilePlace,
    FileScope,
    Room,
    SentFile,
)

_M = MESSAGES.c


def _carried() -> Any:
    """What each message carried, one row for each, in the message's own order."""
    return sa.func.jsonb_array_elements(
        sa.cast(sa.func.nullif(_M.media_json, ""), JSONB),
    ).table_valued(
        sa.column("blob", JSONB), with_ordinality="position",
    ).render_derived()


def _is_a_file(blob: Any) -> sa.ColumnElement[bool]:
    """Neither a picture nor a video, by its type or its name; an SVG is a drawing's source."""
    essence = sa.func.split_part(sa.func.coalesce(blob.op("->>")("media_type"), ""), ";", 1)
    mime = sa.func.lower(sa.func.btrim(essence))
    name = sa.func.lower(sa.func.btrim(sa.func.coalesce(blob.op("->>")("filename"), "")))
    return sa.and_(
        sa.or_(mime == "image/svg+xml", ~mime.op("~")("^(image|video)/")),
        ~name.op("~")(rf"\.({'|'.join(PICTURE_ENDINGS)})$"),
        sa.func.jsonb_typeof(blob.op("->")("sha256")) == "string",
    )


def _readable(digest: Any) -> list[sa.ColumnElement[bool]]:
    """What a person's message and its file must be for anybody at all to be shown them."""
    r, d, t = REGISTRY.c, MESSAGE_DELETE.c, BLOB_TOMBSTONE.c
    return [
        _M.is_nora == 0, _M.media_json.is_not(None), _M.hidden_at.is_(None),
        _M.state == "live", _M.exposure == "external", graph_visible(MESSAGES),
        sa.exists().where(r.unit == _M.unit, r.id == _M.graph_id, r.state != "tombstoned"),
        ~sa.exists().where(d.message_id == _M.id, graph_visible(MESSAGE_DELETE, unit=_M.unit)),
        visible_media(digest, unit=_M.unit),
        ~sa.exists().where(t.sha256 == digest, t.deleted_at > _M.recorded_at),
    ]


def _admitted(scope: FileScope) -> sa.ColumnElement[bool]:
    rooms = sorted((r.platform, r.conversation_id, r.unit) for r in scope.rooms)
    return sa.or_(
        sa.and_(_M.conversation_type == "group",
                sa.tuple_(_M.platform, _M.conversation_id, _M.unit).in_(rooms)),
        sa.and_(_M.conversation_type == "dm", _M.unit.in_(sorted(scope.direct_units)),
                _M.direct_owner.in_(sorted(scope.owners))),
    )


def _row(row: Any) -> SentFile:
    blob, group = row.blob, row.conversation_type == "group"
    name = blob.get("filename")
    return SentFile(
        key=FileKey(row.id, row.position), unit=row.unit, sent_ms=row.ts, sender=row.person_id,
        room=Room(row.platform, row.conversation_id, row.unit) if group else None,
        portal=row.platform == PORTAL, sha256=blob["sha256"],
        media_type=str(blob.get("media_type") or ""), size=int(blob.get("size") or 0),
        name=name if isinstance(name, str) else None,
    )


class SqlAttachments:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    @staticmethod
    def _files(*which: sa.ColumnElement[bool]) -> tuple[sa.Select[Any], Any]:
        carried = _carried()
        blob = carried.c.blob
        return sa.select(
            _M.id, _M.unit, _M.platform, _M.conversation_id, _M.conversation_type, _M.ts,
            _M.person_id, blob, carried.c.position,
        ).select_from(MESSAGES.join(carried, sa.true())).where(
            *_readable(blob.op("->>")("sha256")), _is_a_file(blob), *which,
        ), carried.c.position

    async def page(
        self, scope: FileScope, *, after: FilePlace | None, limit: int,
    ) -> tuple[tuple[SentFile, ...], bool]:
        files, position = self._files(_admitted(scope))
        if after is not None:
            files = files.where(_M.ts <= after.sent_ms, sa.or_(
                _M.ts < after.sent_ms,
                sa.tuple_(_M.id, position) > sa.tuple_(
                    sa.literal(after.key.message), sa.literal(after.key.position))))
        unowned, _ = self._files(
            _M.conversation_type == "dm", _M.unit.in_(sorted(scope.direct_units)),
            _M.direct_owner.is_(None), _M.person_id.in_(sorted(scope.owners)))
        async with self._engine.connect() as conn:
            rows = (await conn.execute(
                files.order_by(_M.ts.desc(), _M.id, position).limit(limit))).all()
            missing = (await conn.execute(unowned.limit(1))).first() is not None
        return tuple(_row(row) for row in rows), not missing

    async def file(self, scope: FileScope, key: FileKey) -> SentFile | None:
        files, position = self._files(_admitted(scope), _M.id == key.message)
        files = files.where(position == key.position)
        async with self._engine.connect() as conn:
            row = (await conn.execute(files)).one_or_none()
        return None if row is None else _row(row)
