"""A document a portal message was asked about: its title for whoever may read it, and for a turn
only a document of the portal room itself, since no other room's crosses into it unshared."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping

from nora.agent.egress import released
from nora.domain.asked_about import AboutReference, AskedAbout, short_name
from nora.domain.documents import DocumentReaders, DocumentStore, DocumentSummary
from nora.domain.lineage import PORTAL
from nora.domain.values import parse_uuid as _uuid


class AskedAboutDocuments:
    def __init__(
        self, *, store: DocumentStore, readers: DocumentReaders,
        screen: Callable[[str], str | None],
    ) -> None:
        self._store = store
        self._screen = screen
        self._readers = readers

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
        return released(summary.title, self._screen)

    async def _readable(
        self, viewer: str, about: Iterable[AboutReference],
    ) -> dict[AboutReference, DocumentSummary]:
        """Access is asked again once they are read: what it no longer covers is left out."""
        asked = {ref: key for ref in about if (key := _uuid(ref.id)) is not None}
        if not asked:
            return {}
        found = {summary.id: summary for summary in await self._store.visible_among(
            document_ids=frozenset(asked.values()), reader=await self._readers.oneself(viewer))}
        if not found:
            return {}
        after = await self._readers.oneself(viewer)
        return {ref: summary for ref, key in asked.items()
                if (summary := found.get(key)) is not None and after.may_read(summary)}


def _belongs(summary: DocumentSummary, viewer: str, room: str) -> bool:
    return summary.platform == PORTAL and summary.conversation_id in (room, viewer)
