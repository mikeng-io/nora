"""Ask who is in the room and who asks before limiting the list, so only readable IDs can fill it.
Include archived and deleted IDs for restoration.
Render no block without a requester; a slow or failed read returns an unavailable view, never a
wrong ID."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime

from nora.domain.documents import (
    DocumentAuthority,
    DocumentReader,
    DocumentReaders,
    DocumentStore,
    DocumentSummary,
    joined_sources,
)
from nora.domain.documents_context import (
    DOCUMENTS_SHOWN,
    PUT_AWAY_SHOWN,
    DocumentLine,
    DocumentsView,
)
from nora.domain.lineage import Lineage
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
        readers: DocumentReaders,
        shown: int = DOCUMENTS_SHOWN,
        put_away: int = PUT_AWAY_SHOWN,
        timeout: float = 1.0,
        autonomous_screen: Callable[[str], str | None] | None = None,
    ) -> None:
        self._autonomous_screen = autonomous_screen
        self._store = store
        self._room_ids = room_ids
        self._readers = readers
        self._clock = clock
        self._metrics = metrics
        self._shown = shown
        self._put_away = put_away
        self._timeout = timeout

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
        as_of_ms = person_id.as_of_ms if isinstance(person_id, DocumentAuthority) else None
        try:
            ids = self._room_ids(platform, conversation_id) | {conversation_id}

            async def lists() -> tuple[tuple[DocumentSummary, ...], ...]:
                # Asking who is there is part of the read, so it shares the read's time limit.
                reader: DocumentReader = await self._readers.in_room(
                    platform, conversation_id, person_id)
                if autonomous and (platform, conversation_id) not in reader.places:
                    raise PermissionError("Shared document authority is unavailable")
                # The store asks before each limit, so a limit counts only what is open here.
                return await asyncio.gather(
                    self._store.list_room(
                        platform=platform,
                        conversation_ids=ids,
                        limit=self._shown + 1,
                        reader=reader,
                        as_of_ms=as_of_ms,
                    ),
                    self._store.list_room(
                        platform=platform,
                        conversation_ids=ids,
                        limit=0 if autonomous else self._put_away,
                        reader=reader,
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
                datetime.fromtimestamp(as_of_ms / 1000, UTC) if as_of_ms is not None
                else self._clock()
            ),
            put_away=tuple(_line(d) for d in away),  # bounded by the read's own limit
            sources=tuple(
                Lineage.from_json(joined_sources((d.platform, d.conversation_id), *d.sources))
                for d in (*found[: self._shown], *away)),
        )


def _line(d: DocumentSummary) -> DocumentLine:
    return DocumentLine(
        title=d.title,
        document_id=str(d.id),
        revision=d.revision,
        revised_at=d.updated_at,
        state=d.state,
    )
