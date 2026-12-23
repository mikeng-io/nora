"""Word that the files people sent changed, on the transaction of the write that causes it. A
notice names a group room, or the holder of a direct one and never its address."""

from __future__ import annotations

import logging

import sqlalchemy as sa
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.api import ContractName
from nora.domain.changes import Change, ChangeKind
from nora.domain.media import blobs_from_media_json, is_sent_file
from nora.infra.sql.changes import publish
from nora.infra.sql.schema import MESSAGES
from nora.infra.sql.vanishing import vanishes

_M = MESSAGES.c
log = logging.getLogger("nora.infra.sql.attachment_notices")


async def tell_files(
    conn: AsyncConnection, kind: ChangeKind, *which: sa.ColumnElement[bool],
) -> None:
    """Publish `kind` once for each room in which a message that `which` selects, and that is
    shown as the transaction sees it now, carried a file: before a write that hides one.

    The write goes on when this fails: a reader who was not told reads old news until the next
    word, and a message that was not written is gone."""
    try:
        async with conn.begin_nested():
            await _tell(conn, kind, *which)
    except SQLAlchemyError as exc:  # Its text may hold what the message says.
        log.error("no word of a changed file: error=%s", type(exc).__name__)


async def _tell(conn: AsyncConnection, kind: ChangeKind, *which: sa.ColumnElement[bool]) -> None:
    rows = await conn.execute(sa.select(
        _M.unit, _M.platform, _M.conversation_id, _M.conversation_type, _M.direct_owner,
        _M.media_json,
    ).where(_M.is_nora == 0, _M.media_json.is_not(None), _M.unit.is_not(None),
            _M.hidden_at.is_(None), vanishes(_M.raw_json).is_not(True), *which))
    scopes = {
        (row.unit, row.platform, row.conversation_id) if row.conversation_type == "group"
        else (row.unit, row.direct_owner)
        for row in rows if any(map(is_sent_file, blobs_from_media_json(row.media_json)))
    }
    for scope in sorted(scope for scope in scopes if all(scope)):
        await publish(conn, Change(ContractName.FILES, ("attachments",), scope, kind))
