"""A document a portal message was asked about: its title for whoever may read it, and for a turn
only a document of the portal room itself, since no other room's crosses into it unshared."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping
from uuid import UUID

from nora.agent.egress import mask_coordinates
from nora.domain.asked_about import AboutReference, AskedAbout, short_name
from nora.domain.documents import DocumentStore, DocumentSummary, RoomKey, may_read
from nora.domain.lineage import PORTAL
from nora.domain.managed import CheckResult

#: The rooms that name a person; a `CheckResult` when that could not be asked.
NamedRooms = Callable[[str], Awaitable[frozenset[RoomKey] | CheckResult]]


class AskedAboutDocuments:
    def __init__(
        self, *, store: DocumentStore, named_rooms: NamedRooms,
        screen: Callable[[str], str | None],
    ) -> None:
        self._store = store
        self._screen = screen
        self._named_rooms = named_rooms

    async def names(
        self, viewer: str, about: frozenset[AboutReference], room: str | None = None,
    ) -> Mapping[AboutReference, str]:
        """The titles of those documents `viewer` may read now, and with `room` only of those
        that belong to that portal room."""
        found = await self._readable(viewer, about)
        return {ref: name for ref, summary in found.items()
                if (room is None or _belongs(summary, viewer, room))
                and (title := self._title(summary)) and (name := short_name(title)) is not None}

    async def read(self, viewer: str, room: str, about: AboutReference) -> AskedAbout | None:
        """The document for a turn in the portal room `room`, when it belongs to that room."""
        summary = (await self._readable(viewer, (about,))).get(about)
        if summary is None or not _belongs(summary, viewer, room) or (
                (title := self._title(summary)) is None):
            return None
        return AskedAbout(text=title, at=summary.updated_at, state=summary.state,
                          by=summary.created_by)

    def _title(self, summary: DocumentSummary) -> str | None:
        """Its title as any other text is released: coordinates masked, then screened."""
        masked = mask_coordinates(summary.title)
        return None if self._screen(masked) else masked

    async def _readable(
        self, viewer: str, about: Iterable[AboutReference],
    ) -> dict[AboutReference, DocumentSummary]:
        """Access is asked again once they are read: what it no longer covers is left out."""
        asked = {ref: key for ref in about if (key := _uuid(ref.id)) is not None}
        if not asked:
            return {}
        found = {summary.id: summary for summary in await self._store.visible_among(
            document_ids=frozenset(asked.values()), person_id=viewer,
            rooms=await self._rooms(viewer))}
        after = await self._rooms(viewer) if found else frozenset()
        return {ref: summary for ref, key in asked.items()
                if (summary := found.get(key)) is not None and may_read(summary, viewer, after)}

    async def _rooms(self, viewer: str) -> frozenset[RoomKey]:
        rooms = await self._named_rooms(viewer)
        if isinstance(rooms, CheckResult):
            raise LookupError("the rooms naming a person are unavailable")
        return rooms


def _belongs(summary: DocumentSummary, viewer: str, room: str) -> bool:
    return summary.platform == PORTAL and summary.conversation_id in (room, viewer)


def _uuid(raw: str) -> UUID | None:
    try:
        return UUID(raw)
    except ValueError:
        return None
