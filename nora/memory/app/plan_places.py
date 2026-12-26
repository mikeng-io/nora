"""The plans whose place was not looked up on a map yet, as the job that does so sees them."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from nora.memory.domain.events import EventPlace


@dataclass(frozen=True, slots=True)
class PlanToPlace:
    unit: str
    id: str
    places: tuple[EventPlace, ...]


class PlansToPlace(Protocol):
    async def to_place(
        self, limit: int, *, besides: Collection[str] = (),
    ) -> Sequence[PlanToPlace]:
        """The next ones first, without `besides`; a plan that is over needs no place on a map."""
        ...

    async def keep(
        self, unit: str, id_: str,
        found: Mapping[tuple[str, str | None], tuple[float, float] | None],
    ) -> bool:
        """Store what each search gave; False when the plan says none of them any more."""
        ...
