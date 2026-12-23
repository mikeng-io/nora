"""A portal turn's tools read its person's room by owner, as its prompt does."""

from __future__ import annotations

import time
from typing import Any

from nora.domain.lineage import PORTAL
from nora.domain.media import TranscriptKind
from nora.domain.models import TranscriptRow
from nora.domain.ports import RecordStore


async def portal_owners(access: Any, conversation_id: str) -> frozenset[str]:
    """The person's canonical id and each former one: whose lines their portal room holds."""
    person = await access.canonical_person(conversation_id) or conversation_id
    return frozenset({person, *await access.former_persons(person)})


class PortalRoomRecords:
    """The record store for a portal turn: its own room's windows read by owner, the rest as is."""

    def __init__(
        self, store: RecordStore, history: Any, access: Any, conversation_id: str,
    ) -> None:
        self._store, self._history = store, history
        self._access, self._conversation_id = access, conversation_id

    def __getattr__(self, name: str) -> Any:
        return getattr(self._store, name)

    async def recent(
        self, *, conversation_id: str, limit: int, as_of_ms: int | None = None,
        kind: TranscriptKind = "all",
    ) -> list[TranscriptRow]:
        if conversation_id != self._conversation_id:
            return await self._store.recent(
                conversation_id=conversation_id, limit=limit, as_of_ms=as_of_ms, kind=kind)
        return await self._window(limit, None, as_of_ms, kind)

    async def recent_before(
        self, *, conversation_id: str, before_ts: int, limit: int, as_of_ms: int | None = None,
        kind: TranscriptKind = "all",
    ) -> list[TranscriptRow]:
        if conversation_id != self._conversation_id:
            return await self._store.recent_before(
                conversation_id=conversation_id, before_ts=before_ts, limit=limit,
                as_of_ms=as_of_ms, kind=kind)
        return await self._window(limit, before_ts, as_of_ms, kind)

    async def media_rows(
        self, *, platform: str, conversation_id: str, since_ts: int, limit: int,
        as_of_ms: int | None = None,
    ) -> list[TranscriptRow]:
        if (platform, conversation_id) != (PORTAL, self._conversation_id):
            return await self._store.media_rows(
                platform=platform, conversation_id=conversation_id, since_ts=since_ts,
                limit=limit, as_of_ms=as_of_ms)
        # ponytail: her own files count towards `limit`; a query of its own past a thousand.
        rows = await self._window(limit, None, as_of_ms, "media")
        return [row for row in reversed(rows) if row.ts >= since_ts and not row.is_nora]

    async def external_file_rows(
        self, *, platform: str, conversation_id: str, since_ts: int, limit: int,
        as_of_ms: int | None = None,
    ) -> list[TranscriptRow]:
        if (platform, conversation_id) != (PORTAL, self._conversation_id):
            return await self._store.external_file_rows(
                platform=platform, conversation_id=conversation_id, since_ts=since_ts,
                limit=limit, as_of_ms=as_of_ms)
        rows = await self._window(limit, None, as_of_ms, "all")
        return [row for row in reversed(rows)
                if row.ts >= since_ts and not row.is_nora and row.external_files_json]

    async def _window(
        self, limit: int, before_ts: int | None, as_of_ms: int | None, kind: TranscriptKind,
    ) -> list[TranscriptRow]:
        """Raises when it cannot be read: a failed read, never an empty room."""
        if self._history is None:
            raise LookupError("portal lines unwired")
        now_ms = as_of_ms if as_of_ms is not None else int(time.time() * 1000)
        try:
            owners = await portal_owners(self._access, self._conversation_id)
            hits, _, _ = await self._history.direct_rows(
                owners, portal=True, end_ms=now_ms + 1 if before_ts is None else before_ts,
                as_of_ms=now_ms, limit=limit, kind=kind)
        except Exception as error:  # noqa: BLE001 — the type alone: a message can name the person
            raise LookupError(f"portal lines unread ({type(error).__name__})") from None
        return [hit.row for hit in hits]
