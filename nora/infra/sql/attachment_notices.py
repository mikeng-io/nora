"""Word that the files people sent changed, on the transaction of the write that causes it. A
notice names a group room, or the holder of a direct one and never its address."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.api import ContractName
from nora.domain.changes import Change, ChangeKind
from nora.domain.media import blobs_from_media_json, is_sent_file
from nora.infra.sql.changes import publish
from nora.infra.sql.schema import MESSAGES

_M = MESSAGES.c


async def tell_files(
    conn: AsyncConnection, kind: ChangeKind, *which: sa.ColumnElement[bool],
) -> None:
    """Publish `kind` once for each room in which a message that `which` selects, and that is
    shown as the transaction sees it now, carried a file: before a write that hides one."""
    rows = await conn.execute(sa.select(
        _M.unit, _M.platform, _M.conversation_id, _M.conversation_type, _M.direct_owner,
        _M.media_json,
    ).where(_M.is_nora == 0, _M.media_json.is_not(None), _M.unit.is_not(None),
            _M.hidden_at.is_(None), *which))
    scopes = {
        (row.unit, row.platform, row.conversation_id) if row.conversation_type == "group"
        else (row.unit, row.direct_owner)
        for row in rows if any(map(is_sent_file, blobs_from_media_json(row.media_json)))
    }
    for scope in sorted(scope for scope in scopes if all(scope)):
        await publish(conn, Change(ContractName.FILES, ("attachments",), scope, kind))
