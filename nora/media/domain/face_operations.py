"""What a person says of their own face in the gallery: the record of each saying, and the ports
that apply it. No record holds a name, a hash or how a face compared."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol
from uuid import UUID

from nora.media.domain.faces import Face
from nora.media.domain.gallery import PostMedium

FaceOperationKind = Literal["name_own_face", "refuse_name", "remove_reference"]
FaceOperationOutcome = Literal["complete", "rejected"]
FaceRejection = Literal[
    "no_such_mark", "no_such_medium", "no_such_reference", "recognition_off", "already_named",
    "taken_back",
    "operation_conflict",
]

#: Whether the person may still see what they were shown; it raises when nobody can say.
StillSeen = Callable[[], Awaitable[bool]]


class FaceCommitUncertainError(Exception):
    """An operation's commit answer was lost; whether it committed is unknown."""


class FaceChangedError(Exception):
    """What the operation was decided on changed before it was written, so nothing was."""


@dataclass(frozen=True, slots=True)
class FaceOperation:
    """One saying of `actor`, about a mark, a picture or a reference by its id."""

    actor: str
    id: UUID
    kind: FaceOperationKind
    subject: str


@dataclass(frozen=True, slots=True)
class FaceOperationRecord:
    """One stored record, read back only by its actor. `turned_off` is whether it turned their
    recognition off."""

    operation: FaceOperation
    outcome: FaceOperationOutcome
    reason: FaceRejection | None
    turned_off: bool
    recorded_at: datetime


@dataclass(frozen=True, slots=True)
class FaceWrite:
    """What a write did: `written` (this call's record), `repeat` (the first one of the same
    operation) or `conflict` (the id holds another operation, so there is no record)."""

    status: Literal["written", "repeat", "conflict"]
    record: FaceOperationRecord | None = None


@dataclass(frozen=True, slots=True)
class OwnFace:
    """The face a person says is theirs, the medium it is in, `others`: the sightings of other
    people in that post when it was asked whom they name, and `since`: when the person said so."""

    medium: PostMedium
    face: Face
    others: frozenset[str]
    since: datetime


class ToldSightings(Protocol):
    """Memory's sightings, as a person's own word writes them."""

    async def hold(self, conn: Any, unit: str) -> None:
        """Let nobody dispute or forget a claim of the unit until the caller commits."""
        ...

    async def others(self, unit: str, item: str, person_ids: tuple[str, ...]) -> frozenset[str]:
        """The standing sightings of anybody else in the item."""
        ...

    async def tell(
        self, conn: Any, *, unit: str, item: str, person_ids: tuple[str, ...], picture: str,
        others: frozenset[str],
    ) -> bool:
        """Name the person in the item as told by them, in place of any sighting of theirs, on the
        transaction that holds their lock. False when `others` or the item changed."""
        ...


class FaceOperations(Protocol):
    """The records and the effects they are written with, both or neither. Each effect raises
    `FaceChangedError` or `FaceCommitUncertainError` when it could not be applied as asked."""

    async def operation(self, actor: str, operation_id: UUID) -> FaceOperationRecord | None: ...

    async def asked(
        self, actor: str, operation_id: UUID,
    ) -> tuple[datetime, FaceOperationRecord | None]:
        """The time now, by the clock that everything said is kept by, and what the id holds."""
        ...

    async def reject(self, operation: FaceOperation, reason: FaceRejection) -> FaceWrite:
        """Record that nothing was applied, unless the id already holds a record."""
        ...

    async def name_own_face(
        self, operation: FaceOperation, own: OwnFace, still: StillSeen,
    ) -> FaceWrite: ...

    async def refuse_name(
        self, operation: FaceOperation, picture: str, still: StillSeen,
    ) -> FaceWrite: ...

    async def remove_reference(
        self, operation: FaceOperation, reference_id: UUID,
    ) -> FaceWrite:
        """Rejected when the reference is not theirs or not there."""
        ...
