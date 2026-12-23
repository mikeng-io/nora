"""The files people uploaded and did not send yet, in Postgres."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.blobs import BlobKeyTakenError
from nora.domain.media import MediaBlob, SentFile
from nora.infra.sql.blob_refs import held_elsewhere
from nora.infra.sql.schema_file_uploads import FILE_UPLOADS, KEPT

_U = FILE_UPLOADS.c
_LAPSED = _U.begun_at <= sa.func.clock_timestamp() - KEPT


def _blob(row: sa.Row[tuple[object, ...]]) -> MediaBlob:
    return MediaBlob(sha256=row.sha256, media_type=row.media_type, size=row.size,
                     width=row.width, height=row.height)


def _read(row: sa.Row[tuple[object, ...]]) -> MediaBlob | None:
    if row.read_sha256 is None:
        return None
    return replace(_blob(row), sha256=row.read_sha256, size=row.read_size)


class SqlFileUploads:
    """Satisfies `UploadRecord` and `LapsedUploads` of `nora.media`, and a line's taking of
    files. A record that waited too long is nobody's any more: only the cleaning sees it."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def begin(self, person_id: str, key: UUID, sha256: str) -> MediaBlob | None:
        fresh = insert(FILE_UPLOADS).values(person_id=person_id, key=key, sha256=sha256)
        fresh = fresh.on_conflict_do_update(
            index_elements=[_U.person_id, _U.key], where=_LAPSED,
            set_={"sha256": sha256, "begun_at": sa.func.clock_timestamp(), "media_type": None,
                  "size": None, "width": None, "height": None, "read_sha256": None,
                  "read_size": None})
        async with self._engine.begin() as conn:
            await conn.execute(fresh)
            row = (await conn.execute(sa.select(FILE_UPLOADS).where(
                _U.person_id == person_id, _U.key == key))).one()
        if row.sha256 != sha256:
            raise BlobKeyTakenError
        return None if row.media_type is None else _blob(row)

    async def finish(self, person_id: str, key: UUID, file: SentFile) -> None:
        blob, read = file.kept, file.read
        async with self._engine.begin() as conn:
            held = await conn.execute(sa.update(FILE_UPLOADS).where(
                _U.person_id == person_id, _U.key == key, _U.sha256 == blob.sha256,
            ).values(media_type=blob.media_type, size=blob.size,
                     width=blob.width, height=blob.height,
                     read_sha256=read and read.sha256, read_size=read and read.size))
            if held.rowcount != 1:
                raise LookupError("the upload's record is gone")

    async def find(
        self, owners: frozenset[str], keys: frozenset[UUID],
    ) -> Mapping[UUID, SentFile]:
        async with self._engine.connect() as conn:
            rows = (await conn.execute(sa.select(FILE_UPLOADS).where(
                *_theirs(owners, keys)))).all()
        return {row.key: SentFile(_blob(row), _read(row)) for row in rows}

    async def lapsed(self, limit: int) -> tuple[str, ...]:
        query = (sa.select(_U.sha256).where(_LAPSED).group_by(_U.sha256)
                 .order_by(sa.func.min(_U.begun_at)).limit(limit))
        async with self._engine.connect() as conn:
            return tuple((await conn.execute(query)).scalars())

    async def held_elsewhere(self, sha256: str) -> bool:
        async with self._engine.connect() as conn:
            return bool(await held_elsewhere(conn, [sha256]))

    async def forget(self, sha256: str) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(sa.delete(FILE_UPLOADS).where(_U.sha256 == sha256, _LAPSED))


def _theirs(owners: frozenset[str], keys: frozenset[UUID]) -> tuple[sa.ColumnElement[bool], ...]:
    """Held files of these owners that still wait for a message."""
    return (_U.person_id.in_(sorted(owners)), _U.key.in_(sorted(keys)),
            _U.media_type.is_not(None), ~_LAPSED)


async def take_files(
    conn: AsyncConnection, owners: frozenset[str], keys: frozenset[UUID],
) -> bool:
    """Take the files out of what waits, in the transaction that writes the line that names them:
    whether each was there. The row lock lets one line have a file, and keeps the cleaning off."""
    taken = await conn.execute(
        sa.delete(FILE_UPLOADS).where(*_theirs(owners, keys)).returning(_U.key))
    return set(taken.scalars()) == keys
