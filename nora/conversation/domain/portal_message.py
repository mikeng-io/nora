"""A person's message to Nora on her own surface: the line it is recorded as, and the ports
that find it by its operation and write it with the turn it is owed."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from nora.domain.models import NormalizedMessage

#: The most characters one message holds once trimmed.
MESSAGE_MAX_CHARS = 4000


@dataclass(frozen=True, slots=True)
class PortalLine:
    """A line said in a portal room, found by the operation that recorded it."""

    message_id: int
    #: What it said, or None when it can no longer be read.
    body: str | None
    recorded_at: datetime


@dataclass(frozen=True, slots=True)
class PortalMessageRecord:
    """What a `message` operation recorded: never its text."""

    id: UUID
    message_id: str
    recorded_at: datetime


class PortalLines(Protocol):
    """The portal room's lines by operation, and the one write of a line with its turn."""

    async def find(self, owners: frozenset[str], operation_id: UUID) -> PortalLine | None:
        """The line one of `owners` recorded for `operation_id` in their portal room, or None."""
        ...

    async def record(self, message: NormalizedMessage, *, person_id: str) -> int:
        """Commit the line, owned by `person_id`, with its owed turn; its row id."""
        ...
