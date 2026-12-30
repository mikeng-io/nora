"""Private rooms of an invented story: what somebody says to Nora alone, through the message
operation of her web app, the one private chat she keeps."""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.app.bridge_obligations import enqueue_portal_turn
from nora.conversation import AttachedFile, PortalMessages, SqlPortalLines
from nora.domain.api import OperationOutcome
from nora.domain.media import MediaBlob, SentFile
from nora.infra.sql.bridge_store import WORK_TERMINAL
from nora.infra.sql.schema import BRIDGE_WORK
from nora.media import clean_copy, measures_of, media_type_of
from nora.subject.eval_evidence import EvidenceError
from nora.subject.journey import JourneyDriver
from nora.subject.story import Event, given
from nora.subject.story_unit import body, picture_bytes, voice_bytes

_POLL_SECONDS = 0.02


class _Uploads:
    """The files on their way with a message, in memory: the table the web app keeps them in tells
    their age by the real time, at which a story's are long too old."""

    def __init__(self, blobs: Any) -> None:
        self._blobs = blobs
        self._held: dict[UUID, SentFile] = {}

    async def put(self, key: UUID, data: bytes) -> SentFile:
        """Keep the file as sent, and of a picture the copy Nora reads."""
        kept = await self._blob(data)
        copy = clean_copy(data) if kept.media_type.startswith("image/") else None
        file = SentFile(kept, kept if copy is None else await self._blob(copy))
        self._held[key] = file
        return file

    async def _blob(self, data: bytes) -> MediaBlob:
        media_type = media_type_of(data, size=len(data))
        width, height = measures_of(data, media_type) or (None, None)
        return MediaBlob(await self._blobs.put(data=data), media_type, len(data), width=width,
                         height=height)

    async def find(
        self, _owners: frozenset[str], keys: frozenset[UUID],
    ) -> Mapping[UUID, SentFile]:
        return {key: self._held[key] for key in keys if key in self._held}

    async def take(
        self, _conn: AsyncConnection, _owners: frozenset[str], keys: frozenset[UUID],
    ) -> bool:
        taken = {key for key in keys if self._held.pop(key, None) is not None}
        return taken == keys


class PrivateRooms:
    def __init__(self, driver: JourneyDriver) -> None:
        deps, engine = driver.subject.deps, driver.engine
        self._driver, self._engine, self._access = driver, engine, deps.access
        self._unit = driver.subject.unit
        if deps.blobs is None:
            raise EvidenceError("story: the subject keeps no files")
        self._uploads = _Uploads(deps.blobs)
        self._lines = SqlPortalLines(
            records=deps.record_store,
            owe_turn=functools.partial(enqueue_portal_turn, store=driver.runtime.store),
            take_files=self._uploads.take)

    async def upload(self, event: Event) -> tuple[AttachedFile, str] | None:
        """Send the event's file ahead of its message; the digest is of what Nora will read."""
        if event.kind != "picture" and event.voice is None:
            return None
        key = uuid5(NAMESPACE_URL, f"story/{event.id}/file")
        file = await self._uploads.put(
            key, picture_bytes(event) if event.kind == "picture" else voice_bytes(event))
        return AttachedFile(key, voice=event.voice is not None), given(file.read).sha256

    async def say(self, event: Event, file: AttachedFile | None) -> int:
        """Send the event at its own time and return the row that records it."""
        at = datetime.fromtimestamp(event.stamp_ms / 1000, UTC)
        messages = PortalMessages(
            lines=self._lines, access=self._access, primary_unit=lambda: self._unit,
            answered=True, clock=lambda: at,
            files=self._uploads)
        answer = await messages.take(
            actor=event.who, operation_id=self.operation(event), text=body(event),
            attachments=() if file is None else (file,))
        if answer.outcome is not OperationOutcome.COMPLETE or answer.payload is None:
            raise EvidenceError(f"story: {event.id} was not taken in private ({answer.outcome})")
        return int(answer.payload.message_id)

    @staticmethod
    def operation(event: Event) -> UUID:
        return uuid5(NAMESPACE_URL, f"story/{event.id}")

    async def answered(self, row_id: int, *, behind: int = 0) -> str:
        """Wait until the turn that the message is owed has ended, `behind` others, and return its
        tag."""
        work = BRIDGE_WORK.c
        turn = sa.select(work.state, work.payload["tag_id"].astext).where(
            work.kind == "turn", work.event_id.is_(None),
            work.payload["message_row_id"].astext == str(row_id))
        async with asyncio.timeout(
                (self._driver.subject.cfg.llm.timeout_seconds + 60) * (1 + behind)):
            while True:
                async with self._engine.connect() as conn:
                    state, tag = (await conn.execute(turn)).one()
                if state in {"done", "intentional_skip"}:
                    return str(tag)
                if state in WORK_TERMINAL or self._driver.task is None or self._driver.task.done():
                    raise EvidenceError(f"story: a private turn ended {state}")
                await asyncio.sleep(_POLL_SECONDS)
