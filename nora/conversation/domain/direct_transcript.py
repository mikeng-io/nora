"""A person's direct room as the transcript read sees it: one scope across their accounts."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from nora.domain.transcript_history import RecordHit, RecordQuery

RoomKey = tuple[str, str]


@dataclass(frozen=True)
class DirectScope:
    """The platform conversations of one person's direct room, its unit, and the room
    references a row's lineage may name and still be shown there."""

    unit: str
    rooms: tuple[RoomKey, ...]
    aliases: frozenset[str]

    def __post_init__(self) -> None:
        if not self.unit or not self.rooms or not self.aliases:
            raise ValueError("a direct scope needs a unit, rooms and their aliases")


#: The viewer's direct scope; None when they hold no admitted direct room. Raises when the
#: account map or the grant cannot be read, so an outage is never a shorter transcript.
DirectScopeSource = Callable[[str], Awaitable[DirectScope | None]]


class TranscriptRows(Protocol):
    """The pinned transcript reader Nora's own direct-room read uses
    (`SqlTranscriptHistory.context_rows`)."""

    async def context_rows(
        self, q: RecordQuery, *, as_of_ms: int, unit: str | None = None,
        wake_rooms: frozenset[str] | None = None, direct: bool = False,
    ) -> tuple[tuple[RecordHit, ...], bool, frozenset[int]]: ...
