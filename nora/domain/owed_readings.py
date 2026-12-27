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
    #: Whose the reading is, None for a private room and where it was not noted.
    unit: str | None = None


@dataclass(frozen=True, slots=True)
class Turn:
    """One process's turn at one item: how many later looks it has had, this one included, when it
    was last sent, and when the turn runs out, which no other turn at it shares."""

    looks: int
    since_ms: int
    until_ms: int


class OwedReadings(Protocol):
    """Every method raises when the store cannot answer."""

    async def owe(
        self, *, sha256: str, label: str, platform: str, conversation_id: str, now_ms: int,
        most_looks: int, unit: str | None,
    ) -> None:
        """Mark an unread item as due now, unless a process is reading it. The looks it has had
        still count, up to `most_looks`."""
        ...

    async def take_turn(
        self, *, sha256: str, now_ms: int, until_ms: int, look: bool,
    ) -> Turn | None:
        """The turn to read a due item, held until `until_ms`; None when there is none to take.
        Only a later `look` is counted, never the read of an item that was just sent."""
        ...

    async def put_back(
        self, *, sha256: str, until_ms: int, reason: str, due_ms: int | None,
    ) -> None:
        """End the turn held until `until_ms` without a reading: due again at `due_ms`, or given
        up with None."""
        ...

    async def due_readings(self, *, now_ms: int, limit: int) -> tuple[OwedReading, ...]:
        """Unread items whose time has come, longest waiting first, without withdrawn ones."""
        ...
