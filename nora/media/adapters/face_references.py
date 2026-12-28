"""Face references in Postgres. Every write takes the person's recognition lock and reads the
choice inside its own transaction, so a learner that read "on" a moment before an off can never
store after the erase. Nothing here logs a vector, a picture hash or a person id."""

from __future__ import annotations

import logging
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, cast
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.changes import media_changed, references_changed
from nora.domain.sightings import TakenBack
from nora.infra.sql.changes import publish
from nora.infra.sql.cognitive_graph_schema import MEDIA_ITEM
from nora.infra.sql.gallery_notices import holds_any, tell_media, text_array
from nora.infra.sql.item_registration import of_units_on
from nora.infra.sql.recognition_lock import lock_people
from nora.infra.sql.room_pictures import named_in_rooms
from nora.infra.sql.schema import SOCIAL_ITEM
from nora.infra.sql.schema_recognition import FACE_REFERENCE, FACE_REFUSAL
from nora.media.domain.face_references import (
    ChoiceOnConnection,
    FaceReference,
    IdentityIds,
    Included,
    LearnedFace,
    MemberUnits,
    ReferencesUnavailableError,
    RoomsNaming,
    SightingsOnConnection,
)
from nora.media.domain.recognition import PersonStanding, Standing

log = logging.getLogger("nora.media.face_references")

_R = FACE_REFERENCE.c
_X = FACE_REFUSAL.c


class FaceReferenceErasure:
    """People's erase port for references: what was learned of a person, in one unit or all."""

    async def erase(
        self, conn: AsyncConnection, person_ids: tuple[str, ...], *, unit: str | None,
    ) -> None:
        where = _R.person_id.in_(person_ids)
        gone = await conn.execute(sa.delete(FACE_REFERENCE).where(
            where if unit is None else sa.and_(where, _R.unit == unit)))
        if gone.rowcount:
            await publish(conn, references_changed(person_ids[0]))


def _own_words(back: Collection[TakenBack], ids: tuple[str, ...]) -> list[TakenBack]:
    """Of what was taken back, what one person said of a sighting of themselves."""
    return [word for word in back if word.author in ids and not set(ids).isdisjoint(word.about)]


def _same_face(face: LearnedFace) -> sa.ColumnElement[bool]:
    """Whether a reference is of `face`, not of another one in its picture."""
    return sa.and_(_R.picture_sha256 == face.picture_sha256, _R.matcher == face.matcher,
                   _R.quality["index"].as_integer() == face.quality.get("index"))


def _row(unit: str, person_id: str, face: LearnedFace) -> dict[str, Any]:
    return {
        "id": uuid4(), "unit": unit, "person_id": person_id, "vector": list(face.vector),
        "matcher": face.matcher, "picture_sha256": face.picture_sha256, "source": face.source,
        "source_at": face.source_at, "quality": dict(face.quality), "confirmed": face.confirmed,
        "learned": face.learned,
    }


def _reference(row: Any) -> FaceReference:
    face = LearnedFace(
        vector=tuple(float(x) for x in row.vector), matcher=row.matcher,
        picture_sha256=row.picture_sha256, source=row.source, source_at=row.source_at,
        quality=dict(row.quality), confirmed=row.confirmed, learned=row.learned,
    )
    return FaceReference(id=row.id, unit=row.unit, person_id=row.person_id, face=face)


@dataclass(frozen=True, slots=True)
class Removed:
    """A reference its person removed, and whether it was their last."""

    turned_off: bool


class SqlFaceReferences:
    """Media's store of references. A person is matched or learned in a unit only while they
    are its member, said yes or are `included` and never said no, and all of it can be read."""

    def __init__(
        self, engine: AsyncEngine, *, choices: ChoiceOnConnection, identity_ids: IdentityIds,
        member_units: MemberUnits, sightings: SightingsOnConnection,
        included: Included | None = None, rooms: RoomsNaming | None = None,
    ) -> None:
        self._included = included
        self._rooms = rooms
        self._engine = engine
        self._choices = choices
        self._identity_ids = identity_ids
        self._member_units = member_units
        self._sightings = sightings
        self._erasure = FaceReferenceErasure()

    @property
    def identity_ids(self) -> IdentityIds:
        """Who reads every id of a person, for whoever locks one before writing here."""
        return self._identity_ids

    async def _family(self, person_id: str) -> tuple[str, ...]:
        ids = await self._identity_ids(person_id)
        if not ids:
            raise ReferencesUnavailableError("the person's ids cannot be read")
        return ids

    async def replace(
        self, unit: str, person_id: str, faces: Sequence[LearnedFace],
    ) -> int:
        """Make `faces` the person's references in `unit`; a learning run never turns anyone
        off. Stores nothing without their yes or outside `unit`; returns how many it kept."""
        ids = await self._family(person_id)
        async with self._engine.begin() as conn:
            return await self.replace_on(conn, unit, ids, faces)

    async def _holdable(self, conn: AsyncConnection, unit: str, ids: tuple[str, ...]) -> bool:
        """Lock the person, then ask whether anything may be held of them in `unit`."""
        await lock_people(conn, ids)
        # A leave, an off and a link take this lock too, so what they changed is seen here.
        return (await self._identity_ids(ids[0]) == ids
                and unit in await self._member_units(ids[0])
                and ids in await self._choices.agreed(
                    conn, (ids,), included=await self._included_in(unit, (ids,))))

    async def _included_in(
        self, unit: str, people: Collection[tuple[str, ...]],
    ) -> Collection[tuple[str, ...]]:
        return () if self._included is None else await self._included(people, unit)

    async def replace_on(
        self, conn: AsyncConnection, unit: str, ids: tuple[str, ...], faces: Sequence[LearnedFace],
    ) -> int:
        """`replace` inside the caller's transaction, under the person's lock. A confirmed one is
        the person's word: it stands as it is now, and `faces` say only whether it is learned."""
        if not await self._holdable(conn, unit, ids):
            return 0
        refused = await self._refused_on(conn, ids)
        ours = sa.and_(_R.unit == unit, _R.person_id.in_(ids))
        before = {(row.picture_sha256, row.confirmed) for row in await conn.execute(
            sa.select(_R.picture_sha256, _R.confirmed).where(ours))}
        said = {picture for picture, confirmed in before if confirmed} - refused
        await conn.execute(sa.delete(FACE_REFERENCE).where(
            ours, ~(_R.confirmed & _R.picture_sha256.in_(said))))
        for face in faces:
            if face.confirmed:  # Said again of another face meanwhile, it is not the one weighed.
                await conn.execute(sa.update(FACE_REFERENCE).where(
                    ours, _R.confirmed, _same_face(face)).values(learned=face.learned))
        new = [face for face in faces
               if not face.confirmed and face.picture_sha256 not in refused | said]
        if new:
            await conn.execute(
                sa.insert(FACE_REFERENCE), [_row(unit, ids[0], face) for face in new])
        if before != {(picture, True) for picture in said} | {
                (face.picture_sha256, False) for face in new}:
            await publish(conn, references_changed(ids[0]))
        return len(said) + len(new)

    async def standings(
        self, unit: str, person_ids: Collection[str],
    ) -> dict[str, PersonStanding]:
        """How each person stands in `unit` now, and what they refused. A person whose ids or
        membership cannot be read is unreadable; when the rest cannot be, it raises for everyone."""
        found: dict[str, PersonStanding] = {}
        for person_id in sorted(person_ids):
            try:
                ids = await self._identity_ids(person_id)
                if not ids or unit not in await self._member_units(ids[0]):
                    found[person_id] = PersonStanding(ids or (person_id,), "left")
                    continue
            except Exception as exc:  # noqa: BLE001 — unreadable is never matched
                log.warning("recognition: a person left out unread: %s", type(exc).__name__)
                found[person_id] = PersonStanding((person_id,), "unreadable")
                continue
            found[person_id] = PersonStanding(ids, "nameable")
        # Asked before a connection is held, because access opens its own.
        included, unknown = await self._included_or_unknown(
            unit, {p.ids for p in found.values() if p.standing == "nameable"})
        everyone = {person.ids for person in found.values()}
        try:
            async with self._engine.connect() as conn:
                agreed = await self._choices.agreed(conn, everyone, included=included)
                may_have = agreed if not unknown else await self._choices.agreed(
                    conn, everyone, included=unknown)
                refused = await self._refused_by(conn, everyone)
        except Exception as exc:
            raise ReferencesUnavailableError("the choice or refusals cannot be read") from exc

        def _standing(person: PersonStanding) -> Standing:
            if person.standing != "nameable" or person.ids in agreed:
                return person.standing
            return "unreadable" if person.ids in may_have else "off"

        return {person_id: replace(person, refused=refused[person.ids], standing=_standing(person))
                for person_id, person in found.items()}

    async def _included_or_unknown(
        self, unit: str, people: Collection[tuple[str, ...]],
    ) -> tuple[Collection[tuple[str, ...]], Collection[tuple[str, ...]]]:
        """Who of `people` is included, and who cannot be read, which is no reason to erase them."""
        try:
            return await self._included_in(unit, people), ()
        except Exception as exc:  # noqa: BLE001 - its text may name a person
            log.warning("recognition: who is included was not read: %s", type(exc).__name__)
        included: set[tuple[str, ...]] = set()
        unknown = set()
        for ids in people:
            try:
                included.update(await self._included_in(unit, (ids,)))
            except Exception:  # noqa: BLE001 - said once above
                unknown.add(ids)
        return included, unknown

    async def held(self, unit: str) -> tuple[FaceReference, ...]:
        """Every reference the unit holds, whoever may be matched now."""
        async with self._engine.connect() as conn:
            rows = await conn.execute(
                sa.select(FACE_REFERENCE).where(_R.unit == unit).order_by(_R.person_id, _R.id))
            return tuple(_reference(row) for row in rows)

    async def _refused_on(self, conn: AsyncConnection, ids: tuple[str, ...]) -> frozenset[str]:
        return (await self._refused_by(conn, (ids,)))[ids]

    async def _refused_by(
        self, conn: AsyncConnection, people: Collection[tuple[str, ...]],
    ) -> dict[tuple[str, ...], frozenset[str]]:
        """What each person refused, removed, or took back and never confirmed since."""
        everyone = sorted({i for ids in people for i in ids})
        own = (await conn.execute(sa.select(_X.person_id, _X.picture_sha256).where(
            _X.person_id.in_(everyone)))).all()
        said = (await conn.execute(sa.select(
            _R.person_id, _R.picture_sha256, _R.created_at,
        ).where(_R.confirmed, _R.person_id.in_(everyone)))).all()
        back = await self._sightings.taken_back(conn, everyone)
        found: dict[tuple[str, ...], frozenset[str]] = {}
        for ids in people:
            since: dict[str, datetime] = {}
            for row in said:
                if row.person_id in ids:
                    before = since.get(row.picture_sha256, row.created_at)
                    since[row.picture_sha256] = max(before, row.created_at)
            found[ids] = frozenset(row.picture_sha256 for row in own if row.person_id in ids) | {
                picture for word in _own_words(back, ids) for picture in word.pictures
                if picture not in since or since[picture] < word.at}
        return found

    async def said_since(
        self, conn: AsyncConnection, ids: tuple[str, ...], picture: str, since: datetime,
    ) -> bool:
        """Whether the person, whose lock is held, said after `since` that `picture` does not show
        them, removed its reference, or took back a name in a post that shows it."""
        return bool(await conn.scalar(sa.select(sa.exists().where(
            _X.person_id.in_(ids), _X.picture_sha256 == picture, _X.recorded_at > since,
        )))) or any(picture in word.pictures and word.at > since for word in _own_words(
            await self._sightings.taken_back(conn, ids), ids))

    async def last_learned(self, unit: str) -> datetime | None:
        """When the unit's newest reference was stored."""
        async with self._engine.connect() as conn:
            return cast(datetime | None, await conn.scalar(
                sa.select(sa.func.max(_R.created_at)).where(_R.unit == unit)))

    async def nameable(
        self, conn: AsyncConnection, *, unit: str, person_id: str, reference: str, item: str,
        seen_in: Collection[str] = (),
    ) -> tuple[str, ...] | None:
        """Every id of a person `item` may be said to show, holding their lock until the caller
        commits; None when they are off, left the unit, refused one of the item's pictures that
        they were `seen_in`, or no longer hold the reference from the picture `reference`."""
        ids = await self._identity_ids(person_id)
        if not ids:
            return None
        if not await self._holdable(conn, unit, ids):
            return None
        i = SOCIAL_ITEM.c
        shown = (await conn.execute(
            sa.select(i.media_ref, i.person).where(i.unit == unit, i.graph_id == item))).first()
        if shown is None:
            sent = (await conn.execute(named_in_rooms(
                MEDIA_ITEM.c.unit == unit, MEDIA_ITEM.c.graph_id == item))).first()
            if sent is None or not await self._named_in(sent.platform, sent.conversation_id):
                return None
            pictures, poster = [sent.sha256], None
        else:
            pictures, poster = (shown.media_ref or "").split(","), shown.person
        # What was only claimed reaches no further here than when the faces were compared.
        near = poster in ids or reference in pictures
        rests = await conn.scalar(sa.select(sa.exists().where(
            _R.unit == unit, _R.person_id.in_(ids), _R.picture_sha256 == reference,
            sa.or_(_R.learned, sa.literal(near)))))
        refused = await self._refused_on(conn, ids)
        # They were not compared with what they had refused, so any of it here was refused since.
        return ids if rests and refused.isdisjoint(seen_in or pictures) else None

    async def _named_in(self, platform: str, conversation_id: str) -> bool:
        room = (platform, conversation_id)
        return self._rooms is not None and room in await self._rooms([room])

    async def confirm(
        self, conn: AsyncConnection, unit: str, ids: tuple[str, ...], face: LearnedFace,
    ) -> bool:
        """*That's me*: `face` is the person's one reference from its picture in `unit`, learned
        if it was before, and takes their refusal of that picture back. False when nothing may be
        held of them there."""
        if not await self._holdable(conn, unit, ids):
            return False
        shown_again = face.picture_sha256 in await self._refused_on(conn, ids)
        await conn.execute(sa.delete(FACE_REFUSAL).where(
            _X.person_id.in_(ids), _X.picture_sha256 == face.picture_sha256))
        gone = await conn.scalars(sa.delete(FACE_REFERENCE).where(
            _R.unit == unit, _R.person_id.in_(ids), _R.picture_sha256 == face.picture_sha256,
        ).returning(sa.and_(_R.learned, _same_face(face))))
        await conn.execute(sa.insert(FACE_REFERENCE).values(_row(
            unit, ids[0], replace(face, confirmed=True, learned=any(gone)))))
        await publish(conn, references_changed(ids[0]))
        if shown_again:  # The post may have named them all along, but not on this picture.
            await tell_media(conn, media_changed, SOCIAL_ITEM.c.unit == unit,
                             holds_any(text_array((face.picture_sha256,))))
        return True

    async def remove(
        self, conn: AsyncConnection, ids: tuple[str, ...], reference_id: UUID,
    ) -> Removed | None:
        """The person removes one of their own references, under their lock: its picture is never
        learned from again, the sightings that rested on it are hidden, and removing their last
        one anywhere turns them off. None when it is not theirs or not there."""
        picture = await conn.scalar(sa.delete(FACE_REFERENCE).where(
            _R.id == reference_id, _R.person_id.in_(ids),
        ).returning(_R.picture_sha256))
        if picture is None:
            return None
        await self._refuse(conn, ids, picture)
        await publish(conn, references_changed(ids[0]))
        # One in a unit that is off is shown to nobody, so the last they see is their last.
        if await conn.scalar(sa.select(sa.exists().where(
                _R.person_id.in_(ids), of_units_on(self._engine, _R.unit)))):
            return Removed(turned_off=False)
        await self._choices.record_off(conn, ids[0], set_by=ids[0])
        await self._erasure.erase(conn, ids, unit=None)
        await self._sightings.erase(conn, ids, unit=None)
        return Removed(turned_off=True)

    async def refuse(
        self, conn: AsyncConnection, ids: tuple[str, ...], picture_sha256: str,
    ) -> None:
        """*Not me*, under the person's lock: this picture never names them nor teaches Nora their
        face. The unconfirmed reference that a sighting of its post came nearest to goes too, with
        what rested on it, once they refused every picture of that post. It never turns them off."""
        nearest = await self._sightings.rested_on(conn, ids, picture_sha256)
        lost = await self._refuse(conn, ids, picture_sha256)
        refused = await self._refused_on(conn, ids)
        for unit, picture in sorted({(u, p) for u, p, shown in nearest if shown <= refused}):
            gone = await conn.execute(sa.delete(FACE_REFERENCE).where(
                _R.unit == unit, _R.person_id.in_(ids), _R.picture_sha256 == picture,
                ~_R.confirmed))
            if gone.rowcount:
                lost = True
                await self._sightings.erase_resting(conn, ids, unit, picture)
        if lost:
            await publish(conn, references_changed(ids[0]))

    async def _refuse(
        self, conn: AsyncConnection, ids: tuple[str, ...], picture_sha256: str,
    ) -> bool:
        """Refuse the picture everywhere; whether a reference went with it."""
        # Said again, it is said now, which a *that's me* still under way must find.
        await conn.execute(pg_insert(FACE_REFUSAL).values(
            person_id=ids[0], picture_sha256=picture_sha256,
        ).on_conflict_do_update(
            constraint="pk_face_refusal", set_={"recorded_at": sa.func.clock_timestamp()}))
        gone = await conn.execute(sa.delete(FACE_REFERENCE).where(
            _R.person_id.in_(ids), _R.picture_sha256 == picture_sha256))
        said = await conn.scalars(sa.select(_R.picture_sha256).where(
            _R.person_id.in_(ids), _R.confirmed))
        # One they confirmed and took back since keeps no name on its posts.
        await self._sightings.erase_reference(
            conn, ids, picture_sha256, said=frozenset(said) - await self._refused_on(conn, ids))
        return bool(gone.rowcount)

    async def discard(self, unit: str, references: Collection[FaceReference]) -> None:
        """Delete these of the unit's references, and hide the sightings that rest on them."""
        for ref in references:
            ids = await self._identity_ids(ref.person_id) or (ref.person_id,)
            async with self._engine.begin() as conn:
                await lock_people(conn, ids)
                await conn.execute(sa.delete(FACE_REFERENCE).where(_R.id == ref.id))
                await self._sightings.erase_resting(conn, ids, unit, ref.face.picture_sha256)
                await publish(conn, references_changed(ids[0]))

    async def delete_person(self, person_id: str, *, unit: str | None = None) -> None:
        """Delete a person's references and hide their sightings in `unit`, or in every unit when
        None, also of a person identity no longer knows."""
        ids = await self._identity_ids(person_id) or (person_id,)
        async with self._engine.begin() as conn:
            await lock_people(conn, ids)
            await self._erasure.erase(conn, ids, unit=unit)
            await self._sightings.erase(conn, ids, unit=unit)
