"""What the web app's map shows one person, for Nora's answers in that person's own web chat."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from nora.location.app.days import PastDayReads
from nora.location.app.positions import PositionReads
from nora.location.domain.positions import AdmittedPerson


@dataclass(frozen=True, slots=True)
class MapReads:
    """The map's own reads, so that her words and the page follow one rule on who sees whom."""

    positions: PositionReads
    days: PastDayReads
    timezone: str

    async def admitted(self, viewer: str) -> Mapping[str, AdmittedPerson]:
        """Everyone on `viewer`'s map now; raises when that cannot be told."""
        return await self.positions.snapshot_access(viewer)
