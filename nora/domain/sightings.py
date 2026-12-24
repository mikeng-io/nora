"""The sightings media finds and memory keeps: who a held social item was recognised to show."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


@dataclass(frozen=True, slots=True)
class Sighting:
    """One sure answer: the item, by its graph id in the unit, the person, and the picture of
    the reference their face came nearest to, which finds the sighting if that one is lost.
    `seen_in` are the item's pictures that showed them, or none when all of them may have."""

    item: str
    person_id: str
    reference: str
    matcher: str
    seen_in: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TakenBack:
    """`author` disputed or forgot, `at` that time, a sighting of `about` in a post of these
    pictures."""

    author: str
    about: tuple[str, ...]
    pictures: tuple[str, ...]
    at: datetime


class SightingBook(Protocol):
    """The sightings a unit holds. Every method raises when it cannot answer."""

    async def record(self, unit: str, sightings: Sequence[Sighting]) -> int:
        """Keep each sighting once. One whose person may not be named now is dropped, as is one
        already held or taken back by a person. How many are new."""
        ...

    async def retire_unsupported(self, unit: str, person_id: str, *, still: Collection[str]) -> int:
        """End a person's sightings whose reference is from no picture in `still`. How many."""
        ...

    async def people(self, unit: str) -> frozenset[str]:
        """Everyone a standing sighting of the unit names."""
        ...

    async def ended(self, unit: str) -> str:
        """One value for which of the unit's sightings stand no more, whoever hid or ended them;
        it changes with each one more."""
        ...
