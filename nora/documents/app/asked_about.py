"""A document a portal message was asked about: its title for whoever may read it, and for a turn
only a document of the portal room itself, since no other room's crosses into it unshared."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping
from uuid import UUID

from nora.domain.asked_about import AboutReference, AskedAbout, short_name
from nora.domain.documents import DocumentStore, DocumentSummary, RoomKey, may_read
from nora.domain.lineage import PORTAL
from nora.domain.managed import CheckResult

#: The rooms that name a person; a `CheckResult` when that could not be asked.
NamedRooms = Callable[[str], Awaitable[frozenset[RoomKey] | CheckResult]]


class AskedAboutDocuments:
    def __init__(self, *, store: DocumentStore, named_rooms: NamedRooms) -> None:
        self._store = store
        self._named_rooms = named_rooms

    async def names(
        self, viewer: str, about: frozenset[AboutReference],
    ) -> Mapping[AboutReference, str]:
        """The titles of those documents `viewer` may read now."""
        found = await self._readable(viewer, about)
        return {ref: name for ref, summary in found.items()
                if (name := short_name(summary.title)) is not None}

    async def read(self, viewer: str, room: str, about: AboutReference) -> AskedAbout | None:
        """The document for a turn in the portal room `room`, when it belongs to that room."""
        summary = (await self._readable(viewer, (about,))).get(about)
        if summary is None or summary.platform != PORTAL or (
                summary.conversation_id not in (room, viewer)):
            return None
        return AskedAbout(text=summary.title, at=summary.updated_at, state=summary.state)

    async def _readable(
        self, viewer: str, about: Iterable[AboutReference],
    ) -> dict[AboutReference, DocumentSummary]:
        """Access is asked again once they are read: what it no longer covers is left out."""
        rooms, found = await self._rooms(viewer), {}
        for ref in about:
            if (document_id := _uuid(ref.id)) is not None and (
                stored := await self._store.get_visible(
                    document_id=document_id, person_id=viewer, rooms=rooms)) is not None:
                found[ref] = stored.summary
        after = await self._rooms(viewer) if found else rooms
        return {ref: summary for ref, summary in found.items() if may_read(summary, viewer, after)}

    async def _rooms(self, viewer: str) -> frozenset[RoomKey]:
        rooms = await self._named_rooms(viewer)
        if isinstance(rooms, CheckResult):
            raise LookupError("the rooms naming a person are unavailable")
        return rooms


def _uuid(raw: str) -> UUID | None:
    try:
        return UUID(raw)
    except ValueError:
        return None
