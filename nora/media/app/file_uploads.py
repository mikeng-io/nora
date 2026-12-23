"""Taking a file in from the public door, holding one Nora sends in the portal, and letting go of
what no message took."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID, uuid4

from nora.domain.api import Read, ReadOutcome, Scope, ScopeKind
from nora.domain.blobs import PIECE_BYTES, IncomingBlobs
from nora.domain.media import MediaBlob, SentFile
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
        may_send: Callable[[str], Awaitable[bool]],
        clean_copy: Callable[[bytes], bytes | None], clock: Callable[[], datetime] = _now_utc,
    ) -> None:
        self._record = record
        # Writes a picture again without what its camera wrote; None when it cannot.
        self._clean_copy = clean_copy
        # A picture takes much room uncompressed, so one is written again at a time.
        self._one_picture = asyncio.Lock()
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
            read = await self._read_of(self._blobs, person_id, blob)
            await self._record.finish(person_id, key, SentFile(blob, read))
        return Read(outcome=ReadOutcome.OK, payload=blob, observed_at=observed_at,
                    source=_SOURCE, scope=_SELF_SCOPE)

    async def _read_of(
        self, blobs: IncomingBlobs, person_id: str, blob: MediaBlob,
    ) -> MediaBlob | None:
        """What Nora has of the file: itself, or of any picture the copy made here, once."""
        if not blob.media_type.startswith("image/"):
            return blob
        async with self._one_picture:
            data = await blobs.get(key=blob.sha256)
            if data is None:
                raise LookupError("the picture that was just held is gone")
            copy = await asyncio.to_thread(self._clean_copy, data)
        if copy is None:
            return None
        return await _put_named(self._record, blobs, person_id, copy)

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
        return _told(sha256, bytes(first), size)


def _told(sha256: str, first: bytes, size: int) -> MediaBlob:
    """A held file of `size` bytes that begins with `first`."""
    media_type = media_type_of(first, size=size)
    width, height = measures_of(first, media_type) or (None, None)
    return MediaBlob(sha256, media_type, size, width=width, height=height)


async def _put_named(
    record: UploadRecord, blobs: BlobStore | IncomingBlobs, person_id: str, data: bytes,
) -> MediaBlob:
    """Hold a file that no key of a client names: recorded first, so that the cleaning finds it
    when nothing comes to name it."""
    sha256 = await asyncio.to_thread(lambda: hashlib.sha256(data).hexdigest())
    await record.begin(person_id, uuid4(), sha256)
    await blobs.put(data=data)
    return _told(sha256, data[:PIECE_BYTES], len(data))


async def hold_sent(
    record: UploadRecord, blobs: BlobStore, person_id: str, files: Sequence[OutboundAttachment],
) -> tuple[MediaBlob, ...]:
    """Files she sends in a person's portal room, held for the line that will name them."""
    return tuple([
        replace(await _put_named(record, blobs, person_id, file.content), filename=file.filename)
        for file in files])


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
        interrupted is finished by the next. What fails is left for that one and the rest is done;
        then the first failure is raised, so that it is told and counted."""
        failed: list[Exception] = []
        gone = 0
        if self._drop_unfinished is not None:
            try:
                await self._drop_unfinished(UNFINISHED_SECONDS)
            except Exception as error:  # noqa: BLE001 — raised below, after the rest
                failed.append(error)
        for sha256 in await self._record.lapsed(CLEANED_AT_ONCE):
            try:
                gone += await self._let_go(sha256)
            except Exception as error:  # noqa: BLE001 — raised below, after the rest
                failed.append(error)
        if failed:
            log.warning("%d steps of cleaning unsent files failed, %d files went",
                        len(failed), gone)
            raise failed[0]
        return gone

    async def _let_go(self, sha256: str) -> int:
        gone = 0
        if not await self._record.held_elsewhere(sha256):
            if await self._blobs.delete(key=sha256, idle_seconds=PUT_GRACE_SECONDS) == "kept":
                return 0
            gone = 1
        await self._record.forget(sha256)
        return gone
