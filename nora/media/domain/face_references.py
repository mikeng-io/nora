"""A face reference: the numbers learned from one picture of a member's face in one unit, and
what the store of them needs from the owners of the choice and of identity."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

FACE_VECTOR_LENGTH = 128

#: The canonical id of a person followed by every former id, or None when unknown.
IdentityIds = Callable[[str], Awaitable[tuple[str, ...] | None]]


@dataclass(frozen=True)
class LearnedFace:
    """One reference a learning run gives a person: its numbers, the matcher that made them,
    the picture's hash, the item or post it came from and when, how good the crop was, and
    whether the person confirmed it."""

    vector: tuple[float, ...]
    matcher: str
    picture_sha256: str
    source: str
    source_at: datetime
    quality: Mapping[str, float | int | bool]
    confirmed: bool = False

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
