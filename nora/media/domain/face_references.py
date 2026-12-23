"""A face reference: the numbers learned from one picture of a member's face in one unit, and
what the store of them needs from the owners of the choice and of identity."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from nora.media.domain.faces import Face, Reference

FACE_VECTOR_LENGTH = 128

#: The canonical id of a person followed by every former id, or None when unknown.
IdentityIds = Callable[[str], Awaitable[tuple[str, ...] | None]]
#: The units a person is a member of now.
MemberUnits = Callable[[str], Awaitable[tuple[str, ...]]]


@dataclass(frozen=True)
class LearnedFace:
    """One reference a learning run gives a person: its numbers, the matcher that made them,
    the picture's hash, the item or post it came from and when, how good the crop was, whether
    the person confirmed it, and whether what Nora learned bears it out."""

    vector: tuple[float, ...]
    matcher: str
    picture_sha256: str
    source: str
    source_at: datetime
    quality: Mapping[str, float | int | bool]
    confirmed: bool = False
    learned: bool = True

    def __post_init__(self) -> None:
        if len(self.vector) != FACE_VECTOR_LENGTH:
            raise ValueError(f"a face reference holds {FACE_VECTOR_LENGTH} numbers")


@dataclass(frozen=True)
class FaceReference:
    """A stored reference, under the id it was learned for."""

    id: UUID
    unit: str
    person_id: str
    face: LearnedFace


class ReferencesUnavailableError(RuntimeError):
    """The references, or what decides who may be matched, could not be read."""


class ChoiceOnConnection(Protocol):
    """People's choice, read and written on the reference store's own connection."""

    async def off_among(self, conn: Any, person_ids: Sequence[str]) -> frozenset[str]: ...

    async def record_off(self, conn: Any, person_id: str, *, set_by: str) -> None: ...


class SightingsOnConnection(Protocol):
    """Memory's sightings, read and hidden in the transaction that changes the references."""

    async def erase(
        self, conn: Any, person_ids: tuple[str, ...], *, unit: str | None,
    ) -> None: ...

    async def erase_reference(
        self, conn: Any, person_ids: tuple[str, ...], picture: str,
    ) -> None: ...

    async def rested_on(
        self, conn: Any, person_ids: tuple[str, ...], picture: str,
    ) -> frozenset[tuple[str, str]]:
        """The unit, and the picture of the nearest reference, of each standing sighting of the
        person in a post that shows `picture`."""
        ...

    async def erase_resting(
        self, conn: Any, person_ids: tuple[str, ...], unit: str, reference: str,
    ) -> None:
        """Hide the unit's sightings that came nearest to the reference from one picture."""
        ...

    async def taken_back(self, conn: Any, person_ids: tuple[str, ...]) -> frozenset[str]:
        """The pictures of the posts in which the person disputed or forgot a sighting of
        themselves, unless they said since that one of them shows them."""
        ...


def as_learned(face: Face, *, confirmed: bool = False, learned: bool = True) -> LearnedFace:
    """A face as it is stored, with what a later run weighs about it."""
    return LearnedFace(
        vector=face.vector, matcher=face.matcher, picture_sha256=face.picture,
        source=face.occasion, source_at=face.at, confirmed=confirmed, learned=learned, quality={
            "index": face.index, "alone": face.alone, "size_px": face.size_px,
            "detector_score": face.detector_score, "sharpness": face.sharpness,
        },
    )


def as_reference(stored: FaceReference, person: str) -> Reference:
    """A stored reference as one more post of its person, which it keeps counting as."""
    held, quality = stored.face, stored.face.quality
    return Reference(person, Face(
        vector=held.vector, matcher=held.matcher, picture=held.picture_sha256,
        index=int(quality.get("index", 0)), occasion=held.source, at=held.source_at,
        poster=person, alone=bool(quality.get("alone", False)),
        size_px=int(quality.get("size_px", 1)),
        detector_score=float(quality.get("detector_score", 0.0)),
        sharpness=float(quality.get("sharpness", 0.0)),
    ), learned=held.learned)
