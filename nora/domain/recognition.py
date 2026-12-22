"""What recognition shares between areas: who has been told, and the sightings media finds and
memory keeps."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


class RecognitionNotice(Protocol):
    """Whether the [notice](docs/design/media/recognition.md) has reached a person."""

    async def told(self, person_ids: tuple[str, ...]) -> Mapping[str, datetime]:
        """The units the person, under any of `person_ids`, was told in, each with the earliest
        time. Raises when it cannot be read: unknown is never "not told"."""
        ...


class NoticeNotWired:
    """Where the notice is not built, nobody has been told anywhere."""

    async def told(self, person_ids: tuple[str, ...]) -> Mapping[str, datetime]:
        return {}


@dataclass(frozen=True, slots=True)
class Sighting:
    """One sure answer: the item, by its graph id in the unit, the person, and the picture of
    the reference their face came nearest to, which finds the sighting if that one is lost."""

    item: str
    person_id: str
    reference: str
    matcher: str


class SightingBook(Protocol):
    """The sightings a unit holds. Every method raises when it cannot answer."""

    async def record(self, unit: str, sightings: Sequence[Sighting]) -> int:
        """Keep each sighting once. One whose person may not be named now is dropped, as is one
        already held or taken back by a person. How many are new."""
        ...

    async def retire(self, unit: str, person_id: str, *, still: Collection[str]) -> int:
        """End a person's sightings whose reference is from no picture in `still`. How many."""
        ...

    async def people(self, unit: str) -> frozenset[str]:
        """Everyone a standing sighting of the unit names."""
        ...
