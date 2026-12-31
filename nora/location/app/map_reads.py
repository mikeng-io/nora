"""What the web app's map shows one person, for Nora's answers in that person's own web chat."""

from __future__ import annotations

from dataclasses import dataclass

from nora.location.app.days import PastDayReads
from nora.location.app.positions import PositionReads


@dataclass(frozen=True, slots=True)
class MapReads:
    """The map's own reads, in the unit of the chat alone, so that her words and the page agree."""

    positions: PositionReads
    days: PastDayReads
    timezone: str
