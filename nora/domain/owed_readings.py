"""Which held media is still owed a reading: recorded before the message, taken by one process at a
time, and ended by a stored reading or by a reason."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class OwedReading:
    """One due item, with what a reader needs that the arriving message had carried."""

    sha256: str
    media_type: str
    size: int
    label: str
    platform: str
    conversation_id: str
    content: str


@dataclass(frozen=True, slots=True)
class Turn:
    """One process's turn at one item: which try it is, and when the item was last sent."""

    tries: int
    since_ms: int


class OwedReadings(Protocol):
    """Every method raises when the store cannot answer."""

    async def owe(
        self, *, sha256: str, label: str, platform: str, conversation_id: str, now_ms: int,
        most_tries: int,
    ) -> None:
        """Mark an unread item as due now, unless a process is reading it. One that was given up
        gets a single try more."""
        ...

    async def take_turn(self, *, sha256: str, now_ms: int, until_ms: int) -> Turn | None:
        """The turn to read a due item, held until `until_ms`; None when there is none to take."""
        ...

    async def put_back(
        self, *, sha256: str, tries: int, reason: str, due_ms: int | None,
    ) -> None:
        """End the turn that was try number `tries` without a reading: due again at `due_ms`, or
        given up with None."""
        ...

    async def due_readings(self, *, now_ms: int, limit: int) -> tuple[OwedReading, ...]:
        """Unread items whose time has come, longest waiting first, without withdrawn ones."""
        ...
