"""What a person may say of their own face: *that's me*, *not me*, and that a reference goes.
Each is applied once for its id. Nothing here logs a hash, a place, a name or how a face compared,
and what a person may not see is refused like what does not exist."""

from __future__ import annotations

import functools
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from nora.domain.api import OperationAnswer, OperationOutcome, Read, ReadOutcome, Scope, ScopeKind
from nora.media.app.gallery import GalleryReads, PostAuthority, Unsettled, now_utc, posters
from nora.media.app.marks import MarkReads, UnitReferences, by_person, faces_in, looked_at
from nora.media.app.one_look import OneLook
from nora.media.app.whole_gallery import WholeGallery
from nora.media.domain.face_operations import (
    FaceCommitUncertainError,
    FaceOperation,
    FaceOperationKind,
    FaceOperationRecord,
    FaceOperations,
    FaceWrite,
    OwnFace,
    ToldSightings,
)
from nora.media.domain.gallery import GalleryStore, MediumKey, PostMedium, decode_medium
from nora.media.domain.marks import decode_face, face_at, place

log = logging.getLogger("nora.media.gallery")

_SOURCE = "intake.face_operations"
_SCOPE = Scope(kind=ScopeKind.SELF)

Answer = OperationAnswer[FaceOperationRecord]


@dataclass(frozen=True)
class _Shown:
    """A medium its person may see, and what they could read when that was asked."""

    medium: PostMedium
    access: object


class OwnFaces:
    """`look` and `operations` are None while recognition is off, and then nothing is applied."""

    def __init__(
        self, *, store: GalleryStore, posts: PostAuthority, look: OneLook | None,
        references: UnitReferences | None, told: ToldSightings | None,
        operations: FaceOperations | None, clock: Callable[[], datetime] = now_utc,
        rooms: WholeGallery | None = None,
    ) -> None:
        self._rooms = rooms
        self._store = store
        self._posts = posts
        self._look = look
        self._references = references
        self._told = told
        self._operations = operations
        self._clock = clock

    async def apply(
        self, person: str | None, *, operation_id: UUID, kind: FaceOperationKind, subject: str,
    ) -> Answer:
        """Apply one saying of `person`; a repeat answers its first record. Without a person, who
        asks may say none of these."""
        at = self._clock()
        if person is None:
            return self._failed(OperationOutcome.DENIED, at)
        operation = FaceOperation(person, operation_id, kind, subject)
        try:
            write = await self._write(operation)
        except FaceCommitUncertainError as exc:
            log.error("%s commit uncertain: kind=%s error=%s", _SOURCE, kind,
                      type(exc.__cause__ or exc).__name__)
            return self._failed(OperationOutcome.UNCERTAIN, at)
        except Exception as exc:  # noqa: BLE001 — fail closed; nothing was recorded
            level = logging.WARNING if isinstance(exc, Unsettled) else logging.ERROR
            log.log(level, "%s failed: kind=%s error=%s", _SOURCE, kind, type(exc).__name__)
            return self._failed(OperationOutcome.UNAVAILABLE, at)
        # A conflict changes nothing and is never recorded over the first record.
        record = write.record or FaceOperationRecord(
            operation, "rejected", "operation_conflict", turned_off=False, recorded_at=at)
        return OperationAnswer(
            outcome=OperationOutcome(record.outcome), payload=record, observed_at=at,
            source=_SOURCE, scope=_SCOPE)

    async def recorded(
        self, person: str | None, operation_id: str,
    ) -> Read[FaceOperationRecord]:
        """One of the person's own records; without a person there is none."""
        at, record = self._clock(), None
        try:
            if person is not None and self._operations is not None:
                record = await self._operations.operation(person, UUID(operation_id))
        except ValueError:
            pass  # Not an id, so nothing has it.
        except Exception as exc:  # noqa: BLE001 — fail closed as unavailable
            log.error("%s read failed: error=%s", _SOURCE, type(exc).__name__)
            return Read(outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=at,
                        source=_SOURCE, scope=_SCOPE, failed_sources=(_SOURCE,), complete=False)
        return Read(outcome=ReadOutcome.OK if record else ReadOutcome.NOTHING_FOUND,
                    payload=record, observed_at=at, source=_SOURCE, scope=_SCOPE)

    @staticmethod
    def _failed(outcome: OperationOutcome, at: datetime) -> Answer:
        if outcome is OperationOutcome.DENIED:
            return OperationAnswer(outcome=outcome, payload=None, observed_at=at, source=_SOURCE,
                                   scope=_SCOPE)
        return OperationAnswer(outcome=outcome, payload=None, observed_at=at, source=_SOURCE,
                               scope=_SCOPE, failed_sources=(_SOURCE,), complete=False)

    async def _write(self, operation: FaceOperation) -> FaceWrite:
        operations = self._operations
        if operations is None:
            raise Unsettled
        # Before anything else: what the first one took away is not there to be asked about, and
        # whatever the person says from now on is a later word than this one.
        since, first = await operations.asked(operation.actor, operation.id)
        if first is not None:
            return (FaceWrite("repeat", first) if first.operation == operation
                    else FaceWrite("conflict"))
        if operation.kind == "name_own_face":
            return await self._name_own_face(operations, operation, since)
        if operation.kind == "refuse_name":
            return await self._refuse_name(operations, operation)
        try:
            reference = UUID(operation.subject)
        except ValueError:
            return await operations.reject(operation, "no_such_reference")
        return await operations.remove_reference(operation, reference)

    async def _shown(self, person: str, key: MediumKey | None) -> _Shown | None:
        """The medium as `person` may see it now, or None: not theirs to see, or not there."""
        asked = await self._store.medium(key) if key is not None else None
        if key is None or asked is None:
            return None

        seen = await self._posts.read(
            person, asked.unit, functools.partial(self._again, asked), posters, naming=False)
        if seen is None or not seen.loaded or asked.graph_id not in seen.posts:
            return None
        return _Shown(seen.loaded[0], seen.access)

    async def _again(self, asked: PostMedium) -> tuple[PostMedium, ...]:
        now = await self._store.medium(asked.key)
        return () if now is None or now.sha256 != asked.sha256 else (now,)

    async def _still(self, person: str, medium: PostMedium, access: object) -> bool:
        """Asked last before a write: whether the picture is there and theirs to see as before."""
        return bool(await self._again(medium)) and await self._posts.still(person, access)

    async def _refuse_name(self, operations: FaceOperations, operation: FaceOperation) -> FaceWrite:
        key = decode_medium(operation.subject)
        if key is None and self._rooms is not None:
            return await self._refuse_name_in_room(self._rooms, operations, operation)
        shown = await self._shown(operation.actor, key)
        if shown is None:
            return await operations.reject(operation, "no_such_medium")
        # Whether anything named them is not looked at, so it is told to nobody.
        return await operations.refuse_name(
            operation, shown.medium.sha256,
            functools.partial(self._still, operation.actor, shown.medium, shown.access))

    @staticmethod
    async def _refuse_name_in_room(
        rooms: WholeGallery, operations: FaceOperations, operation: FaceOperation,
    ) -> FaceWrite:
        async def _picture() -> str | None:
            shown = await rooms.opened(operation.actor, operation.subject)
            return None if shown is None or shown.room is None else shown.medium.file.sha256

        picture = await _picture()
        if picture is None:
            return await operations.reject(operation, "no_such_medium")

        async def _still() -> bool:
            return await _picture() == picture

        return await operations.refuse_name(operation, picture, _still)

    async def _name_own_face(
        self, operations: FaceOperations, operation: FaceOperation, since: datetime,
    ) -> FaceWrite:
        person, where = operation.actor, decode_face(operation.subject)
        key, box = where or (None, None)
        shown = await self._shown(person, key)
        if key is None or box is None or shown is None:
            return await operations.reject(operation, "no_such_mark")
        medium = shown.medium
        me = await self._posts.nameable(medium.unit, person)
        if me is None:
            return await operations.reject(operation, "recognition_off")
        if self._look is None or self._references is None or self._told is None:
            raise Unsettled
        # Read before the names are, so that whoever is named in between is found by the write.
        others = await self._told.others(medium.unit, medium.graph_id, me.ids)
        found = await looked_at(self._look, medium)
        if found is None:
            raise Unsettled
        index = face_at(found, box)

        seen = await self._posts.read(
            person, medium.unit, functools.partial(self._again, medium), posters)
        if index is None or seen is None or not seen.loaded or medium.graph_id not in seen.posts:
            return await operations.reject(operation, "no_such_mark")
        if not (seen.named and seen.complete):
            raise Unsettled  # Somebody may be named on that face, and nobody can say.
        references, told, poster = await by_person(self._references, medium)
        faces = faces_in(medium, found, poster)
        marks, _ = place(
            key, found, faces, named={p.id for p in seen.posts[medium.graph_id].named},
            viewer=None, references=references, alone=False, told=told)
        if marks[index].person not in (None, me.id):
            return await operations.reject(operation, "already_named")
        return await operations.name_own_face(
            operation, OwnFace(medium, faces[index], others, since),
            functools.partial(self._still, person, medium, seen.access))


@dataclass(frozen=True)
class Gallery:
    """What the public door reads of the gallery, and what a person may say of their own face."""

    reads: GalleryReads | WholeGallery
    marks: MarkReads
    own: OwnFaces
