"""Taking a file in from the public door, holding one Nora sends in the portal, and letting go of
what no message took."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from datetime import UTC, datetime
from uuid import UUID

from nora.domain.api import Read, ReadOutcome, Scope, ScopeKind
from nora.domain.blobs import PIECE_BYTES, IncomingBlobs
from nora.domain.media import MediaBlob
from nora.domain.ports import BlobStore, OutboundAttachment
from nora.media.domain.uploads import LapsedUploads, UploadRecord, measures_of, media_type_of

log = logging.getLogger("nora.media.file_uploads")

_SOURCE = "media.uploads"
_SELF_SCOPE = Scope(kind=ScopeKind.SELF)

#: Bytes put this recently stay, whoever names them: the row that will may still be on its way.
PUT_GRACE_SECONDS = 3600.0
#: No file is a day in coming.
UNFINISHED_SECONDS = 86_400.0
#: How many files one round of the cleaning looks at.
CLEANED_AT_ONCE = 200


def _now_utc() -> datetime:
    return datetime.now(UTC)


class FileUploads:
    """Take a file somebody may send to Nora into custody, under a key of their own."""

    def __init__(
        self, *, record: UploadRecord, blobs: IncomingBlobs | None,
        may_send: Callable[[str], Awaitable[bool]], clock: Callable[[], datetime] = _now_utc,
    ) -> None:
        self._record = record
        self._blobs = blobs
        # Whether this person may say anything to Nora now; it raises when that is not known.
        self._may_send = may_send
        self._clock = clock

    async def take(
        self, person_id: str, key: UUID, sha256: str, pieces: AsyncIterator[bytes],
    ) -> Read[MediaBlob]:
        """The file as it is held. The same file under the same key is taken once. Raises what
        `pieces` raises, and what `BlobUpload` names for other bytes and a key that is taken."""
        observed_at = self._clock()
        if not await self._may_send(person_id):
            return Read(outcome=ReadOutcome.NOTHING_FOUND, payload=None, observed_at=observed_at,
                        source=_SOURCE, scope=_SELF_SCOPE)
        if self._blobs is None:
            raise LookupError("no store takes files here")
        blob = await self._record.begin(person_id, key, sha256)
        if blob is None:
            blob = await self._hold(self._blobs, sha256, pieces)
            await self._record.finish(person_id, key, blob)
        return Read(outcome=ReadOutcome.OK, payload=blob, observed_at=observed_at,
                    source=_SOURCE, scope=_SELF_SCOPE)

    @staticmethod
    async def _hold(
        blobs: IncomingBlobs, sha256: str, pieces: AsyncIterator[bytes],
    ) -> MediaBlob:
        first = bytearray()

        async def _seen() -> AsyncIterator[bytes]:
            async for piece in pieces:
                if len(first) < PIECE_BYTES:
                    first.extend(piece[:PIECE_BYTES - len(first)])
                yield piece

        size = await blobs.take(sha256=sha256, pieces=_seen())
        media_type = media_type_of(bytes(first), size=size)
        width, height = measures_of(bytes(first), media_type) or (None, None)
        return MediaBlob(sha256, media_type, size, width=width, height=height)


async def hold_sent(
    blobs: BlobStore, files: Sequence[OutboundAttachment],
) -> tuple[MediaBlob, ...]:
    """Files she sends in the portal, put into custody for the line that will name them."""
    held = []
    for file in files:
        first = file.content[:PIECE_BYTES]
        media_type = media_type_of(first, size=len(file.content))
        width, height = measures_of(first, media_type) or (None, None)
        held.append(MediaBlob(
            await blobs.put(data=file.content), media_type, len(file.content), file.filename,
            width=width, height=height))
    return tuple(held)


class LapsedFiles:
    """Lets go of the bytes and the record of every file that no message took in time."""

    def __init__(
        self, *, record: LapsedUploads, blobs: BlobStore,
        drop_unfinished: Callable[[float], Awaitable[int]] | None = None,
    ) -> None:
        self._record = record
        self._blobs = blobs
        # Clears the store of parts left by a process that died while a file was coming in.
        self._drop_unfinished = drop_unfinished

    async def prune_all(self) -> int:
        """One round; how many files went. A record outlives its bytes, so a round that was
        interrupted is finished by the next."""
        gone = 0
        if self._drop_unfinished is not None:
            await self._drop_unfinished(UNFINISHED_SECONDS)
        for sha256 in await self._record.lapsed(CLEANED_AT_ONCE):
            if not await self._record.held_elsewhere(sha256):
                if await self._blobs.delete(
                    key=sha256, idle_seconds=PUT_GRACE_SECONDS) == "kept":
                    continue
                gone += 1
            await self._record.forget(sha256)
        return gone
