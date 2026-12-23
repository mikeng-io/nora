"""The record of what people say of their own faces, each written with its effect in one Postgres
transaction, under the person's recognition lock and then the claim lock of a unit it changes."""

from __future__ import annotations

import contextlib
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.infra.sql.held_media import shown_media
from nora.infra.sql.recognition_lock import lock_people
from nora.infra.sql.schema import SOCIAL_ITEM
from nora.infra.sql.schema_recognition import FACE_OPERATION
from nora.media.adapters.face_references import SqlFaceReferences
from nora.media.domain.face_operations import (
    FaceChangedError,
    FaceCommitUncertainError,
    FaceOperation,
    FaceOperationRecord,
    FaceRejection,
    FaceWrite,
    OwnFace,
    StillSeen,
    ToldSightings,
)
from nora.media.domain.face_references import (
    IdentityIds,
    ReferencesUnavailableError,
    as_learned,
)

_O = FACE_OPERATION.c

#: What an effect came to: why nothing was applied, or whether it turned the person off.
_Effect = Callable[[AsyncConnection, tuple[str, ...]], Awaitable[FaceRejection | bool]]


def _record(row: Any) -> FaceOperationRecord:
    return FaceOperationRecord(
        FaceOperation(row.actor, row.id, row.kind, row.subject), outcome=row.outcome,
        reason=row.reason, turned_off=row.turned_off, recorded_at=row.recorded_at)


async def _find(
    conn: AsyncConnection, actor: str, operation_id: UUID,
) -> FaceOperationRecord | None:
    row = (await conn.execute(sa.select(FACE_OPERATION).where(
        _O.actor == actor, _O.id == operation_id))).one_or_none()
    return None if row is None else _record(row)


async def _write(
    conn: AsyncConnection, operation: FaceOperation, reason: FaceRejection | None, *,
    turned_off: bool = False,
) -> FaceWrite:
    """Record it, or answer what the id already holds."""
    row = (await conn.execute(pg_insert(FACE_OPERATION).values(
        actor=operation.actor, id=operation.id, kind=operation.kind, subject=operation.subject,
        outcome="rejected" if reason else "complete", reason=reason, turned_off=turned_off,
    ).on_conflict_do_nothing().returning(FACE_OPERATION))).one_or_none()
    if row is not None:
        return FaceWrite("written", _record(row))
    first = await _find(conn, operation.actor, operation.id)
    if first is None:  # The row that won the key was rolled back since.
        raise RuntimeError("an operation's id is held by no committed record")
    return FaceWrite("repeat", first) if first.operation == operation else FaceWrite("conflict")


class SqlFaceOperations:
    """`engine` holds the one connection of a write: who the person is and what they may see are
    asked elsewhere while it is open, so a request's own small pool cannot supply it."""

    def __init__(
        self, engine: AsyncEngine, *, reads: AsyncEngine, references: SqlFaceReferences,
        told: ToldSightings, identity_ids: IdentityIds,
    ) -> None:
        self._engine = engine
        self._reads = reads
        self._references = references
        self._told = told
        self._identity_ids = identity_ids

    async def operation(self, actor: str, operation_id: UUID) -> FaceOperationRecord | None:
        async with self._reads.connect() as conn:
            return await _find(conn, actor, operation_id)

    async def asked(
        self, actor: str, operation_id: UUID,
    ) -> tuple[datetime, FaceOperationRecord | None]:
        async with self._reads.connect() as conn:
            now = (await conn.execute(sa.select(sa.func.clock_timestamp()))).scalar_one()
            return now, await _find(conn, actor, operation_id)

    async def reject(self, operation: FaceOperation, reason: FaceRejection) -> FaceWrite:
        async with self._reads.begin() as conn:
            return await _write(conn, operation, reason)

    async def name_own_face(
        self, operation: FaceOperation, own: OwnFace, still: StillSeen,
    ) -> FaceWrite:
        """Keep the face as the person's own and name them in its post, as told by them."""
        medium = own.medium

        async def _effect(conn: AsyncConnection, ids: tuple[str, ...]) -> FaceRejection | bool:
            if not await still():
                raise FaceChangedError
            await self._told.hold(conn, medium.unit)
            if await self._references.said_since(conn, ids, medium.sha256, own.since):
                return "taken_back"
            shown = shown_media((), SOCIAL_ITEM.c.id == str(medium.key.post))
            held = (await conn.execute(sa.select(shown.c.network, shown.c.item_id).where(
                shown.c.position == medium.key.position, shown.c.sha256 == medium.sha256,
            ))).one_or_none()
            if held is None:
                raise FaceChangedError
            face = as_learned(own.face)
            face = replace(face, source=f"{held.network}:{held.item_id}",
                           quality={**face.quality, "own_post": medium.poster in ids})
            if not await self._references.confirm(conn, medium.unit, ids, face):
                raise FaceChangedError
            if not await self._told.tell(
                    conn, unit=medium.unit, item=medium.graph_id, person_ids=ids,
                    picture=medium.sha256, others=own.others):
                raise FaceChangedError
            return False

        return await self._apply(operation, _effect)

    async def refuse_name(
        self, operation: FaceOperation, picture: str, still: StillSeen,
    ) -> FaceWrite:
        """Take the person's name off the picture for good."""
        async def _effect(conn: AsyncConnection, ids: tuple[str, ...]) -> bool:
            if not await still():
                raise FaceChangedError
            await self._references.refuse(conn, ids, picture)
            return False

        return await self._apply(operation, _effect)

    async def remove_reference(self, operation: FaceOperation, reference_id: UUID) -> FaceWrite:
        """Remove one of the person's references; rejected when it is not theirs or not there."""
        async def _effect(conn: AsyncConnection, ids: tuple[str, ...]) -> FaceRejection | bool:
            removed = await self._references.remove(conn, ids, reference_id)
            return "no_such_reference" if removed is None else removed.turned_off

        return await self._apply(operation, _effect)

    async def _apply(self, operation: FaceOperation, effect: _Effect) -> FaceWrite:
        """The effect and its record, both or neither, once for each id."""
        ids = await self._identity_ids(operation.actor)
        if not ids:
            raise ReferencesUnavailableError("the person's ids cannot be read")
        async with self._engine.connect() as conn:
            transaction = await conn.begin()
            committed = False
            try:
                await lock_people(conn, ids)
                if await self._identity_ids(operation.actor) != ids:
                    raise FaceChangedError  # Linked meanwhile: the lock is not all of theirs.
                came_to = await effect(conn, ids)
                reason = came_to if isinstance(came_to, str) else None
                written = await _write(conn, operation, reason, turned_off=came_to is True)
                if written.status != "written":
                    return written  # Another was first with this id: the effect is undone below.
                try:
                    await transaction.commit()
                except Exception as exc:
                    raise FaceCommitUncertainError from exc
                committed = True
                return written
            finally:
                if not committed:
                    with contextlib.suppress(Exception):  # Never hide what left it open.
                        await transaction.rollback()
