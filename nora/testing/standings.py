"""The bulk read of people for test stand-ins that answer one person at a time."""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from nora.domain.managed import PersonStanding


class StandingsOneByOne:
    """`standings_of` for a stand-in that answers `canonical_person`, `person`, `identity_held`."""

    async def standings_of(self: Any, person_ids: Collection[str]) -> dict[str, PersonStanding]:
        found: dict[str, PersonStanding] = {}
        for asked in person_ids:
            if (person := await self.canonical_person(asked)) is not None:
                found[asked] = PersonStanding(
                    await self.person(person), (person,), await self.identity_held(person))
        return found
