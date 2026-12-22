"""Face references in Postgres. Every write takes the person's recognition lock and reads the
choice inside its own transaction, so a learner that read "on" a moment before an off can never
store after the erase. Nothing here logs a vector, a picture hash or a person id."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.recognition import RecognitionNotice
from nora.infra.sql.recognition_lock import lock_people
from nora.infra.sql.schema_recognition import FACE_REFERENCE, FACE_REFUSAL
from nora.media.domain.face_references import (
    ChoiceOnConnection,
    FaceReference,
    IdentityIds,
    LearnedFace,
    ReferencesUnavailableError,
)

log = logging.getLogger("nora.media.face_references")

_R = FACE_REFERENCE.c
_X = FACE_REFUSAL.c


class FaceReferenceErasure:
    """People's erase port for references: what was learned of a person, in one unit or all."""

    async def erase(
        self, conn: AsyncConnection, person_ids: tuple[str, ...], *, unit: str | None,
    ) -> None:
        where = _R.person_id.in_(person_ids)
        await conn.execute(sa.delete(FACE_REFERENCE).where(
            where if unit is None else sa.and_(where, _R.unit == unit)))


def _reference(row: Any) -> FaceReference:
    face = LearnedFace(
        vector=tuple(float(x) for x in row.vector), matcher=row.matcher,
        picture_sha256=row.picture_sha256, source=row.source, source_at=row.source_at,
        quality=dict(row.quality), confirmed=row.confirmed,
    )
    return FaceReference(id=row.id, unit=row.unit, person_id=row.person_id, face=face)


class SqlFaceReferences:
    """Media's store of references. A person is matched or learned in a unit only once they were
    told there, are not off under any id, and their ids can be read."""

    def __init__(
        self, engine: AsyncEngine, *, choices: ChoiceOnConnection, notice: RecognitionNotice,
        identity_ids: IdentityIds,
    ) -> None:
        self._engine = engine
        self._choices = choices
        self._notice = notice
        self._identity_ids = identity_ids
        self._erasure = FaceReferenceErasure()

    async def _family(self, person_id: str) -> tuple[str, ...]:
        ids = await self._identity_ids(person_id)
        if not ids:
            raise ReferencesUnavailableError("the person's ids cannot be read")
        return ids

    async def replace(
        self, unit: str, person_id: str, faces: Sequence[LearnedFace],
    ) -> int:
        """Make `faces` the person's references in `unit`; a learning run never turns anyone
        off. Stores nothing for a person not told in `unit` or off; returns how many it kept."""
        ids = await self._family(person_id)
        if unit not in await self._notice.told(ids):
            return 0
        async with self._engine.begin() as conn:
            return await self.replace_on(conn, unit, ids, faces)

    async def replace_on(
        self, conn: AsyncConnection, unit: str, ids: tuple[str, ...], faces: Sequence[LearnedFace],
    ) -> int:
        """`replace` inside the caller's transaction, under the lock, after the choice check."""
        await lock_people(conn, ids)
        if await self._choices.off_among(conn, ids):
            return 0
        refused = set(await conn.scalars(
            sa.select(_X.picture_sha256).where(_X.person_id.in_(ids))))
        await self._erasure.erase(conn, ids, unit=unit)
        kept = [face for face in faces if face.picture_sha256 not in refused]
        if kept:
            await conn.execute(sa.insert(FACE_REFERENCE), [{
                "id": uuid4(), "unit": unit, "person_id": ids[0], "vector": list(face.vector),
                "matcher": face.matcher, "picture_sha256": face.picture_sha256,
                "source": face.source, "source_at": face.source_at,
                "quality": dict(face.quality), "confirmed": face.confirmed,
            } for face in kept])
        return len(kept)

    async def for_matching(self, unit: str) -> tuple[FaceReference, ...]:
        """A unit's references, without anyone off, not told in this unit, or unreadable."""
        async with self._engine.connect() as conn:
            rows = (await conn.execute(
                sa.select(FACE_REFERENCE).where(_R.unit == unit).order_by(_R.person_id, _R.id)
            )).all()
            families: dict[str, tuple[str, ...]] = {}
            for person_id in {row.person_id for row in rows}:
                try:
                    ids = await self._identity_ids(person_id)
                    told = await self._notice.told(ids) if ids else {}
                except Exception as exc:  # noqa: BLE001 — unreadable is never matched
                    log.warning("recognition: a person left out unread: %s", type(exc).__name__)
                    continue
                if ids and unit in told:
                    families[person_id] = ids
            try:
                off = await self._choices.off_among(
                    conn, [i for ids in families.values() for i in ids])
            except Exception as exc:
                raise ReferencesUnavailableError("the choice cannot be read") from exc
        allowed = {pid for pid, ids in families.items() if not off.intersection(ids)}
        return tuple(_reference(row) for row in rows if row.person_id in allowed)

    async def remove(self, reference_id: UUID, person_id: str) -> bool:
        """The person removes one of their own references: its picture is never learned from
        again, and removing their last one anywhere turns them off. False when it is not
        theirs or not there."""
        ids = await self._family(person_id)
        async with self._engine.begin() as conn:
            await lock_people(conn, ids)
            picture = await conn.scalar(sa.delete(FACE_REFERENCE).where(
                _R.id == reference_id, _R.person_id.in_(ids),
            ).returning(_R.picture_sha256))
            if picture is None:
                return False
            await self._refuse_on(conn, ids, picture)
            left = await conn.scalar(sa.select(sa.exists().where(_R.person_id.in_(ids))))
            if not left:
                await self._choices.record_off(conn, ids[0], set_by=person_id)
        return True

    async def refuse(self, person_id: str, picture_sha256: str) -> None:
        """*Not me*: this picture is kept out of the person's learning and its references go.
        It never turns them off."""
        ids = await self._family(person_id)
        async with self._engine.begin() as conn:
            await lock_people(conn, ids)
            await self._refuse_on(conn, ids, picture_sha256)

    async def _refuse_on(
        self, conn: AsyncConnection, ids: tuple[str, ...], picture_sha256: str,
    ) -> None:
        await conn.execute(pg_insert(FACE_REFUSAL).values(
            person_id=ids[0], picture_sha256=picture_sha256).on_conflict_do_nothing())
        await conn.execute(sa.delete(FACE_REFERENCE).where(
            _R.person_id.in_(ids), _R.picture_sha256 == picture_sha256))

    async def delete_person(self, person_id: str, *, unit: str | None = None) -> None:
        """Delete a person's references in `unit`, or in every unit when None."""
        ids = await self._family(person_id)
        async with self._engine.begin() as conn:
            await lock_people(conn, ids)
            await self._erasure.erase(conn, ids, unit=unit)
