"""Word that what people sent in rooms changed, its pictures in the gallery too, on the
transaction of the write that causes it. A notice names a group room, or the holder of a direct one
and never its address."""

from __future__ import annotations

import logging
from collections.abc import Collection
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.api import ContractName
from nora.domain.changes import Change, ChangeKind
from nora.domain.lineage import PORTAL
from nora.domain.media import blobs_from_media_json, is_sent_file, is_sent_picture
from nora.infra.sql.changes import publish
from nora.infra.sql.schema import MESSAGES
from nora.infra.sql.vanishing import vanishes

_M = MESSAGES.c
log = logging.getLogger("nora.infra.sql.attachment_notices")


def files_as_sent() -> Any:
    """What a message carried; one empty place when the stored text cannot be read."""
    stored = sa.case((sa.func.pg_input_is_valid(_M.media_json, "jsonb"),
                      sa.cast(_M.media_json, JSONB)))
    # A portal line keeps its files as they were sent, and in that order; Nora may have fewer.
    kept = sa.case((sa.and_(_M.platform == PORTAL, sa.func.pg_input_is_valid(
        _M.raw_json, "jsonb")), sa.cast(_M.raw_json, JSONB))).op("->")("files")
    return sa.case((sa.func.jsonb_typeof(kept) == "array", kept),
                   (sa.func.jsonb_typeof(stored) == "array", stored),
                   (sa.func.coalesce(_M.media_json, "") == "", sa.text("'[]'::jsonb")),
                   else_=sa.text("'[null]'::jsonb"))


def carries_files() -> sa.ColumnElement[bool]:
    """Whether a message may have carried any: a portal line also when Nora has none of them."""
    return sa.or_(_M.media_json.is_not(None),
                  sa.and_(_M.platform == PORTAL, _M.raw_json.contains('"files"')))


async def tell_files(
    conn: AsyncConnection, kind: ChangeKind, *which: sa.ColumnElement[bool],
) -> None:
    """Publish `kind` once for each room in which a message that `which` selects, and that is
    shown as the transaction sees it now, carried a file: before a write that hides one."""
    await _tell_all(conn, kind, *which)


async def tell_media_copies(conn: AsyncConnection, originals: Collection[str]) -> None:
    """Publish that the gallery shows more of each room where somebody sent one of `originals`,
    the digests of pictures and videos of which a small copy or a clean film was made."""
    # ponytail: JSON is matched as text, one scan for all of a tick's; an index if that grows.
    named = sa.cast([f"%{sha256}%" for sha256 in originals], pg.ARRAY(sa.Text))
    await _tell_all(conn, ChangeKind.CONTENT_CHANGED, sa.or_(
        _M.media_json.like(sa.any_(named)),
        sa.and_(_M.platform == PORTAL, _M.raw_json.like(sa.any_(named)))), files=False)


async def _tell_all(
    conn: AsyncConnection, kind: ChangeKind, *which: sa.ColumnElement[bool], files: bool = True,
) -> None:
    # The write goes on when this fails: who was not told reads old news until the next word, and
    # a message that was not written is gone.
    try:
        async with conn.begin_nested():
            await _tell(conn, kind, *which, files=files)
    except SQLAlchemyError as exc:  # Its text may hold what the message says.
        log.error("no word of a changed file: error=%s", type(exc).__name__)


async def _tell(
    conn: AsyncConnection, kind: ChangeKind, *which: sa.ColumnElement[bool], files: bool,
) -> None:
    rows = await conn.execute(sa.select(
        _M.unit, _M.platform, _M.conversation_id, _M.conversation_type, _M.direct_owner, _M.body,
        sa.cast(files_as_sent(), sa.Text).label("files"),
    ).where(_M.is_nora == 0, carries_files(), _M.unit.is_not(None),
            _M.hidden_at.is_(None), vanishes(_M.raw_json).is_not(True), *which))
    told: set[tuple[tuple[str, ...], str]] = set()
    for row in rows:
        scope: tuple[str, ...] = (
            (row.unit, row.platform, row.conversation_id) if row.conversation_type == "group"
            else (row.unit, row.direct_owner))
        for blob in blobs_from_media_json(row.files) if all(scope) else ():
            if files and is_sent_file(blob):
                told.add((scope, "attachments"))
            if is_sent_picture(blob, row.body or ""):
                told.add((scope, "media"))
    for scope, collection in sorted(told):
        await publish(conn, Change(ContractName.FILES, (collection,), scope, kind))
