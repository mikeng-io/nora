"""Ask, in one question, which rooms name a person, for the documents change notices."""

from __future__ import annotations

from nora.documents.app.reads import NamedRooms
from nora.documents.domain.changes import NamedRoomsView


class DocumentChangeAudience:
    """Satisfies `nora.domain.changes.ChangeAudience` for the documents contract."""

    def __init__(self, named_rooms: NamedRooms) -> None:
        self._named_rooms = named_rooms

    async def reach(self, person_id: str) -> NamedRoomsView | None:
        rooms = await self._named_rooms(person_id)
        if not isinstance(rooms, frozenset):
            return None
        return NamedRoomsView(rooms)
