"""Ask, in one question, which rooms name a person, for the documents change notices."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from nora.documents.domain.changes import NamedRoomsView
from nora.domain.documents import RoomKey
from nora.domain.managed import CheckResult

#: The rooms that name a person; a `CheckResult` when that could not be asked.
NamedRooms = Callable[[str], Awaitable[frozenset[RoomKey] | CheckResult]]


class DocumentChangeAudience:
    """Satisfies `nora.domain.changes.ChangeAudience` for the files contract."""

    def __init__(self, named_rooms: NamedRooms) -> None:
        self._named_rooms = named_rooms

    async def reach(self, person_id: str) -> NamedRoomsView | None:
        rooms = await self._named_rooms(person_id)
        if not isinstance(rooms, frozenset):
            return None
        return NamedRoomsView(rooms)
