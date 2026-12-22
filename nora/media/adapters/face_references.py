"""Face references in Postgres. Every write takes the person's recognition lock and reads the
choice inside its own transaction, so a learner that read "on" a moment before an off can never
store after the erase. Nothing here logs a vector, a picture hash or a person id."""

from __future__ import annotations

import logging
from collections.abc import Collection, Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any, cast
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.recognition import RecognitionNotice
from nora.infra.sql.recognition_lock import lock_people
from nora.infra.sql.schema import SOCIAL_ITEM
from nora.infra.sql.schema_recognition import FACE_REFERENCE, FACE_REFUSAL
from nora.media.domain.face_references import (
    ChoiceOnConnection,
    FaceReference,
    IdentityIds,
    LearnedFace,
    MemberUnits,
    ReferencesUnavailableError,
    SightingsOnConnection,
)
from nora.media.domain.recognition import PersonStanding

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
    told there, are its member, are not off under any id, and all that can be read."""

    def __init__(
        self, engine: AsyncEngine, *, choices: ChoiceOnConnection, notice: RecognitionNotice,
        identity_ids: IdentityIds, member_units: MemberUnits, sightings: SightingsOnConnection,
    ) -> None:
        self._engine = engine
        self._choices = choices
        self._notice = notice
        self._identity_ids = identity_ids
        self._member_units = member_units
        self._sightings = sightings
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
        off. Stores nothing for a person off, not told in `unit` or not in it; returns how many
        it kept."""
        ids = await self._family(person_id)
        if unit not in await self._notice.told(ids):
            return 0
        async with self._engine.begin() as conn:
            return await self.replace_on(conn, unit, ids, faces)

    async def _holdable(self, conn: AsyncConnection, unit: str, ids: tuple[str, ...]) -> bool:
        """Lock the person, then ask whether anything may be held of them in `unit`. A leave, an
        off and a link take the same lock, so what they changed since `ids` were read is seen."""
        await lock_people(conn, ids)
        return (await self._identity_ids(ids[0]) == ids
                and unit in await self._member_units(ids[0])
                and not await self._choices.off_among(conn, ids))

    async def replace_on(
        self, conn: AsyncConnection, unit: str, ids: tuple[str, ...], faces: Sequence[LearnedFace],
    ) -> int:
        """`replace` inside the caller's transaction, under the person's lock."""
        if not await self._holdable(conn, unit, ids):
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

    async def standing(
        self, unit: str, person_ids: Collection[str],
    ) -> dict[str, PersonStanding]:
        """How each person stands in `unit` now. A person whose ids, membership or notice cannot
        be read is unreadable; a choice that cannot be read raises, for everyone."""
        found: dict[str, PersonStanding] = {}
        for person_id in sorted(person_ids):
            try:
                ids = await self._identity_ids(person_id)
                if not ids or unit not in await self._member_units(ids[0]):
                    found[person_id] = PersonStanding(ids or (person_id,), "left")
                    continue
                told = unit in await self._notice.told(ids)
            except Exception as exc:  # noqa: BLE001 — unreadable is never matched
                log.warning("recognition: a person left out unread: %s", type(exc).__name__)
                found[person_id] = PersonStanding((person_id,), "unreadable")
                continue
            found[person_id] = PersonStanding(ids, "nameable" if told else "withheld")
        try:
            async with self._engine.connect() as conn:
                off = await self._choices.off_among(
                    conn, [i for person in found.values() for i in person.ids])
        except Exception as exc:
            raise ReferencesUnavailableError("the choice cannot be read") from exc
        return {
            person_id: replace(person, standing="off")
            if person.standing in ("nameable", "withheld") and off.intersection(person.ids)
            else person
            for person_id, person in found.items()
        }

    async def held(self, unit: str) -> tuple[FaceReference, ...]:
        """Every reference the unit holds, whoever may be matched now."""
        async with self._engine.connect() as conn:
            rows = await conn.execute(
                sa.select(FACE_REFERENCE).where(_R.unit == unit).order_by(_R.person_id, _R.id))
            return tuple(_reference(row) for row in rows)

    async def for_matching(self, unit: str) -> tuple[FaceReference, ...]:
        """A unit's references, without anyone off, no longer a member, not told in this unit,
        or unreadable."""
        held = await self.held(unit)
        people = await self.standing(unit, {ref.person_id for ref in held})
        return tuple(ref for ref in held if people[ref.person_id].standing == "nameable")

    async def refusals(self, person_ids: Sequence[str]) -> frozenset[str]:
        """The pictures a person refused or removed, under any of their ids."""
        async with self._engine.connect() as conn:
            return frozenset(await conn.scalars(
                sa.select(_X.picture_sha256).where(_X.person_id.in_(person_ids))))

    async def last_learned(self, unit: str) -> datetime | None:
        """When the unit's newest reference was stored."""
        async with self._engine.connect() as conn:
            return cast(datetime | None, await conn.scalar(
                sa.select(sa.func.max(_R.created_at)).where(_R.unit == unit)))

    async def nameable(
        self, conn: AsyncConnection, *, unit: str, person_id: str, reference: str, item: str,
    ) -> tuple[str, ...] | None:
        """Every id of a person `item` may be said to show, holding their lock until the caller
        commits; None when they are off, left the unit, refused one of the item's pictures, or
        no longer hold the reference from the picture `reference`."""
        ids = await self._identity_ids(person_id)
        if not ids:
            return None
        if not await self._holdable(conn, unit, ids):
            return None
        i = SOCIAL_ITEM.c
        refused = sa.exists().where(
            _X.person_id.in_(ids), i.unit == unit, i.graph_id == item,
            _X.picture_sha256 == sa.any_(sa.func.string_to_array(i.media_ref, ",")),
        )
        rests = sa.exists().where(
            _R.unit == unit, _R.person_id.in_(ids), _R.picture_sha256 == reference)
        return ids if await conn.scalar(sa.select(rests & ~refused)) else None

    async def remove(self, reference_id: UUID, person_id: str) -> bool:
        """The person removes one of their own references: its picture is never learned from
        again, the sightings that rested on it are hidden, and removing their last one anywhere
        turns them off. False when it is not theirs or not there."""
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
                await self._sightings.erase(conn, ids, unit=None)
        return True

    async def refuse(self, person_id: str, picture_sha256: str) -> None:
        """*Not me*: this picture is kept out of the person's learning, and its references go
        with the sightings that rested on them. It never turns them off."""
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
        await self._sightings.erase_reference(conn, ids, picture_sha256)

    async def delete_person(self, person_id: str, *, unit: str | None = None) -> None:
        """Delete a person's references and hide their sightings in `unit`, or in every unit when
        None, also of a person identity no longer knows."""
        ids = await self._identity_ids(person_id) or (person_id,)
        async with self._engine.begin() as conn:
            await lock_people(conn, ids)
            await self._erasure.erase(conn, ids, unit=unit)
            await self._sightings.erase(conn, ids, unit=unit)
