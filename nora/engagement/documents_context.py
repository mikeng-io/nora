"""Apply room and requester access before limiting the list so only readable IDs can fill it.
Include archived and deleted IDs for restoration. Open rooms expose only creator-owned documents.
Render no block without a requester; a slow or failed read returns an unavailable view, never a
wrong ID."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from nora.domain.documents import DocumentAuthority, DocumentStore, DocumentSummary, RoomKey
from nora.domain.documents_context import (
    DOCUMENTS_SHOWN,
    PUT_AWAY_SHOWN,
    DocumentLine,
    DocumentsView,
)
from nora.obs.metrics import Metrics

log = logging.getLogger("nora.documents.context")


class DocumentsContextReader:
    def __init__(
        self,
        *,
        store: DocumentStore,
        room_ids: Callable[[str, str], frozenset[str]],
        clock: Callable[[], datetime],
        metrics: Metrics,
        shown: int = DOCUMENTS_SHOWN,
        put_away: int = PUT_AWAY_SHOWN,
        timeout: float = 1.0,
        rooms_of: Callable[[str], Awaitable[frozenset[RoomKey]]] | None = None,
        shared_room: Callable[[str, str, str], Awaitable[bool]] | None = None,
        autonomous_screen: Callable[[str], str | None] | None = None,
    ) -> None:
        self._autonomous_screen = autonomous_screen
        self._shared_room = shared_room
        self._store = store
        self._room_ids = room_ids
        self._rooms_of = rooms_of
        self._clock = clock
        self._metrics = metrics
        self._shown = shown
        self._put_away = put_away
        self._timeout = timeout

    async def _shared(self, authority: DocumentAuthority) -> frozenset[RoomKey]:
        """The rooms of an autonomous session that its unit's own people share now."""
        if self._shared_room is None:
            return frozenset()
        return frozenset([
            (p, c) for p, c in authority.rooms if await self._shared_room(authority.unit, p, c)])

    async def read(
        self,
        *,
        platform: str,
        conversation_id: str,
        person_id: str | DocumentAuthority | None,
    ) -> DocumentsView | None:
        """The authorized room index, or None without a requester/capability.

        Successful empty and failed reads remain distinct.
        """
        if person_id is None:
            return None
        autonomous = isinstance(person_id, DocumentAuthority)
        named: frozenset[RoomKey] = frozenset()
        try:
            if isinstance(person_id, DocumentAuthority):
                named = await asyncio.wait_for(self._shared(person_id), timeout=self._timeout)
                if (platform, conversation_id) not in named:
                    return DocumentsView(
                        lines=(), now=self._clock(), unavailable=True,
                        room=f"{platform}:{conversation_id}",
                    )
            ids = self._room_ids(platform, conversation_id) | {conversation_id}

            async def lists() -> tuple[tuple[DocumentSummary, ...], ...]:
                # Naming the rooms is part of the read, so it shares the read's time limit.
                rooms = named
                if not isinstance(person_id, DocumentAuthority) and self._rooms_of is not None:
                    rooms = await self._rooms_of(person_id)
                # The store applies the visibility before each limit, so a limit counts only
                # documents this person may read (Aikido, PR 203).
                return await asyncio.gather(
                    self._store.list_room(
                        platform=platform,
                        conversation_ids=ids,
                        limit=self._shown + 1,
                        person_id=person_id,
                        rooms=rooms,
                    ),
                    self._store.list_room(
                        platform=platform,
                        conversation_ids=ids,
                        limit=0 if autonomous else self._put_away,
                        person_id=person_id,
                        rooms=rooms,
                        states=("archived", "deleted"),
                    ),
                )

            found, away = await asyncio.wait_for(lists(), timeout=self._timeout)
        except Exception:
            log.exception("documents context read failed")
            self._metrics.inc("nora_errors_total", stage="documents_context", platform=platform)
            return DocumentsView(
                lines=(), now=self._clock(), unavailable=True, room=f"{platform}:{conversation_id}"
            )
        if autonomous and self._autonomous_screen and any(
            self._autonomous_screen(d.title) for d in found
        ):
            return DocumentsView(lines=(), now=self._clock(), unavailable=True,
                                 room=f"{platform}:{conversation_id}")
        return DocumentsView(
            room=f"{platform}:{conversation_id}",
            lines=tuple(_line(d) for d in found[: self._shown]),
            not_listed=max(0, len(found) - self._shown),
            now=(
                datetime.fromtimestamp(person_id.as_of_ms / 1000, UTC)
                if isinstance(person_id, DocumentAuthority) and person_id.as_of_ms is not None
                else self._clock()
            ),
            put_away=tuple(_line(d) for d in away),  # bounded by the read's own limit
        )


def _line(d: DocumentSummary) -> DocumentLine:
    return DocumentLine(
        title=d.title,
        document_id=str(d.id),
        revision=d.revision,
        revised_at=d.updated_at,
        state=d.state,
    )
