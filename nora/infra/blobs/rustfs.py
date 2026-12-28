"""Write encrypted bytes under plaintext hashes. Use a fresh nonce per write and skip existence
probes because a separate HEAD introduces a race.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hashlib
import os
from collections import OrderedDict
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from botocore.exceptions import ClientError

from nora.domain.asker import asker_is_there
from nora.domain.blobs import HEAD_BYTES, PIECE_BYTES, BlobBrokenError, CheckedBlob, HeldBlob
from nora.domain.ports import BlobDeletion
from nora.infra.blobs.cipher import NONCE_BYTES, TAG_BYTES, BlobCipher
from nora.infra.blocking import RunBlocking

if TYPE_CHECKING:
    from mypy_boto3_s3.client import S3Client


#: How finely an object's `LastModified` is stamped: whole seconds, rounded
#: down (the HTTP date `HEAD` returns). An object stamped `T` was put at some
#: moment in `[T, T + 1 s)`.
LAST_MODIFIED_RESOLUTION = timedelta(seconds=1)
#: How many checked objects are remembered, each by its key, its ETag and a digest per piece.
_REMEMBERED = 64
#: What is held of a file on its way in: S3 takes no smaller part of an object but the last.
PART_BYTES = 5 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class _Checked:
    """What the check of one object leaves behind: enough to tell any piece read later from
    other bytes, and none of the text but its head."""

    etag: str
    nonce: bytes
    size: int
    head: bytes
    digests: tuple[bytes, ...]


@dataclass(slots=True)
class _Checking:
    """One check, waiting or running, and whoever awaits it."""

    task: asyncio.Task[HeldBlob | _Checked | None]
    askers: list[Callable[[], bool]] = field(default_factory=list)


class RustfsBlobStore:
    """Satisfies `nora.domain.ports.BlobStore` against a real `boto3` S3
    client and bucket (RustFS, or AWS's own)."""

    def __init__(
        self, *, s3_client: S3Client, bucket: str, cipher: BlobCipher,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        run: RunBlocking = asyncio.to_thread, run_check: RunBlocking = asyncio.to_thread,
        run_take: RunBlocking = asyncio.to_thread,
    ) -> None:
        self._s3 = s3_client
        self._bucket = bucket
        self._cipher = cipher
        self._clock = clock
        self._run = run
        self._run_check = run_check
        self._run_take = run_take
        self._checked: OrderedDict[str, _Checked] = OrderedDict()
        self._checking: dict[str, _Checking] = {}

    async def aclose(self) -> None:
        self._s3.close()

    def ensure_bucket(self) -> None:
        """Idempotent bucket creation, called once at startup by the
        composition root — RustFS, like S3, has no implicit bucket. Blocking;
        the caller is responsible for running this off the event loop."""
        try:
            self._s3.head_bucket(Bucket=self._bucket)
        except ClientError:
            self._s3.create_bucket(Bucket=self._bucket)

    async def put(self, *, data: bytes) -> str:
        """Return the plaintext digest so deduplication and verification remain independent of
        storage backend.
        """
        return await self._run(self._put_object, data)

    def _put_object(self, data: bytes) -> str:
        key = hashlib.sha256(data).hexdigest()
        self._put_sealed(key, self._cipher.seal(data))
        return key

    async def take(self, *, sha256: str, pieces: AsyncIterator[bytes]) -> int:
        """Satisfies `nora.domain.blobs.IncomingBlobs`. The object appears whole or not at all:
        its parts are joined only once every byte came and is the one promised."""
        _validate_key(sha256)
        nonce = os.urandom(NONCE_BYTES)
        sealing, whole, size = self._cipher.sealing(nonce), hashlib.sha256(), 0
        part, upload, tags = bytearray(nonce), "", list[str]()
        try:
            async for piece in pieces:
                whole.update(piece)
                size += len(piece)
                part += sealing.update(piece)
                while len(part) >= PART_BYTES:
                    upload = upload or await self._run_take(self._begin, sha256)
                    tags.append(await self._run_take(
                        self._add, sha256, upload, len(tags) + 1, bytes(part[:PART_BYTES])))
                    del part[:PART_BYTES]
            if whole.hexdigest() != sha256:
                raise BlobBrokenError
            part += sealing.finalize() + sealing.tag
            if not upload:
                await self._run_take(self._put_sealed, sha256, bytes(part))
                return size
            tags.append(await self._run_take(
                self._add, sha256, upload, len(tags) + 1, bytes(part)))
            await self._run_take(self._join, sha256, upload, tags)
        except BaseException:
            if upload:
                # The sender may be gone, and their parts must go all the same.
                context = contextvars.copy_context()
                context.run(asker_is_there.set, lambda: True)
                dropping = asyncio.create_task(
                    self._run_take(self._abort, sha256, upload), context=context)
                with contextlib.suppress(Exception):  # `drop_unfinished` clears what stays
                    await asyncio.shield(dropping)
            raise
        return size

    def _put_sealed(self, key: str, sealed: bytes) -> None:
        self._s3.put_object(Bucket=self._bucket, Key=key, Body=sealed)

    def _begin(self, key: str) -> str:
        return self._s3.create_multipart_upload(Bucket=self._bucket, Key=key)["UploadId"]

    def _add(self, key: str, upload: str, number: int, part: bytes) -> str:
        return self._s3.upload_part(
            Bucket=self._bucket, Key=key, UploadId=upload, PartNumber=number, Body=part)["ETag"]

    def _join(self, key: str, upload: str, tags: list[str]) -> None:
        self._s3.complete_multipart_upload(
            Bucket=self._bucket, Key=key, UploadId=upload, MultipartUpload={"Parts": [
                {"ETag": tag, "PartNumber": number} for number, tag in enumerate(tags, start=1)]})

    def _abort(self, key: str, upload: str) -> None:
        self._s3.abort_multipart_upload(Bucket=self._bucket, Key=key, UploadId=upload)

    async def drop_unfinished(self, idle_seconds: float) -> int:
        """Drop the parts of files that began to come in longer ago than this and never came
        whole, because the process that took them stopped; how many files that were."""
        return await self._run(self._drop_unfinished, idle_seconds)

    def _drop_unfinished(self, idle_seconds: float) -> int:
        before = self._clock() - timedelta(seconds=idle_seconds)
        left = [found for page in self._s3.get_paginator("list_multipart_uploads").paginate(
                    Bucket=self._bucket)
                for found in page.get("Uploads", ()) if found["Initiated"] < before]
        for found in left:
            self._abort(found["Key"], found["UploadId"])
        return len(left)

    async def has(self, *, key: str) -> bool:
        """Whether there is an object under `key`; its bytes are not read. Raises as `get` does."""
        _validate_key(key)
        return await self._run(self._head, key) is not None

    async def get(self, *, key: str) -> bytes | None:
        """Only a missing object yields None. Propagate transport and authentication errors
        because they cannot establish absence.
        """
        _validate_key(key)
        return await self._run(self._get_object, key)

    def _get_object(self, key: str) -> bytes | None:
        response = self._object(key)
        return None if response is None else self._cipher.open(response["Body"].read())

    def _object(self, key: str) -> Any:
        try:
            return self._s3.get_object(Bucket=self._bucket, Key=key)
        except self._s3.exceptions.NoSuchKey:
            return None
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code")
            if code in ("NoSuchKey", "404"):
                return None
            raise

    async def open(self, *, key: str) -> CheckedBlob | None:
        """Satisfies `nora.domain.blobs.CheckedBlobs`. A larger object is read once to check it
        and again, a piece at a time, to send it: no connection waits on whoever takes it."""
        _validate_key(key)
        known = self._checked.get(key)
        if known is not None:
            head = await self._run(self._head, key)
            # Without one, the read below tells a missing object from a missing bucket.
            if head is not None and head["ETag"] == known.etag:
                self._remember(key, known)
                return _PiecedBlob(self, key, known)
        found = await self._check_once(key)
        return _PiecedBlob(self, key, found) if isinstance(found, _Checked) else found

    def _remember(self, key: str, checked: _Checked) -> None:
        """Keep `checked` as the newest, whether or not it was dropped meanwhile."""
        self._checked[key] = checked
        self._checked.move_to_end(key)
        while len(self._checked) > _REMEMBERED:
            self._checked.popitem(last=False)

    async def _check_once(self, key: str) -> HeldBlob | _Checked | None:
        """The object's one check: whoever asks while it waits or runs awaits the same one."""
        checking = self._checking.get(key)
        if checking is None:
            askers: list[Callable[[], bool]] = []
            # It belongs to all of them, so it starts while any is there and none can cancel it.
            context = contextvars.copy_context()
            context.run(asker_is_there.set, lambda: any(there() for there in askers))
            checking = _Checking(
                asyncio.create_task(self._check_and_remember(key), context=context), askers)
            self._checking[key] = checking
        asker = asker_is_there.get()
        checking.askers.append(asker)
        try:
            return await asyncio.shield(checking.task)
        finally:
            checking.askers.remove(asker)

    async def _check_and_remember(self, key: str) -> HeldBlob | _Checked | None:
        try:
            found = await self._run_check(self._check, key)
            if isinstance(found, _Checked):
                self._remember(key, found)
            return found
        finally:
            del self._checking[key]

    def _check(self, key: str) -> HeldBlob | _Checked | None:
        """Read the object in order against its tag and its key, keeping it only if small."""
        response = self._object(key)
        if response is None:
            return None
        size = response["ContentLength"] - NONCE_BYTES - TAG_BYTES
        if size < 0:
            raise BlobBrokenError
        with contextlib.closing(response["Body"]) as body:
            nonce = _exactly(body, NONCE_BYTES)
            opening = self._cipher.checking(nonce)
            whole, digests, first = hashlib.sha256(), [], b""
            for at in range(0, size, PIECE_BYTES):
                piece = opening.update(_exactly(body, min(PIECE_BYTES, size - at)))
                whole.update(piece)
                digests.append(hashlib.sha256(piece).digest())
                first = first or piece
            opening.finalize_with_tag(_exactly(body, TAG_BYTES))
        if whole.hexdigest() != key:
            raise BlobBrokenError
        if size <= PIECE_BYTES:
            return HeldBlob(first, key)
        return _Checked(response["ETag"], nonce, size, first[:HEAD_BYTES], tuple(digests))

    async def piece(self, key: str, checked: _Checked, index: int) -> bytes:
        """One piece of a checked object, read again; raises unless it is the bytes checked."""
        return await self._run(self._piece, key, checked, index)

    def _piece(self, key: str, checked: _Checked, index: int) -> bytes:
        offset = index * PIECE_BYTES
        length = min(PIECE_BYTES, checked.size - offset)
        first = NONCE_BYTES + offset
        response = self._s3.get_object(
            Bucket=self._bucket, Key=key, IfMatch=checked.etag,
            Range=f"bytes={first}-{first + length - 1}",
        )
        with contextlib.closing(response["Body"]) as body:
            piece = self._cipher.open_part(checked.nonce, offset, _exactly(body, length))
        # The ETag is the store's word; this is the proof.
        if hashlib.sha256(piece).digest() != checked.digests[index]:
            raise BlobBrokenError
        return piece

    async def delete(self, *, key: str, idle_seconds: float) -> BlobDeletion:
        """Delete idle objects conditionally on the observed ETag because a concurrent put
        refreshes LastModified and changes ciphertext under a fresh nonce.
        """
        _validate_key(key)
        return await self._run(self._delete_object, key, idle_seconds)

    def _delete_object(self, key: str, idle_seconds: float) -> BlobDeletion:
        head = self._head(key)
        if head is None:
            return "absent"
        # Aged from the LATEST moment the put could have been: the stamp is
        # rounded down, so aging from it would read bytes as up to a second
        # older than they are and delete them before their window ends.
        put_by = head["LastModified"] + LAST_MODIFIED_RESOLUTION
        age = (self._clock() - put_by).total_seconds()
        if age < idle_seconds:
            return "kept"
        try:
            self._s3.delete_object(Bucket=self._bucket, Key=key, IfMatch=head["ETag"])
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in ("PreconditionFailed", "412"):
                return "kept"
            raise
        if self._head(key) is not None:
            raise RuntimeError("the object store still holds a deleted blob")
        return "deleted"

    def _head(self, key: str) -> Any:
        try:
            return self._s3.head_object(Bucket=self._bucket, Key=key)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in ("NoSuchKey", "404", "NotFound"):
                return None
            raise


@dataclass(frozen=True, slots=True)
class _PiecedBlob:
    """Satisfies `nora.domain.blobs.CheckedBlob`: a checked object, read again as it is sent."""

    store: RustfsBlobStore
    sha256: str
    checked: _Checked

    @property
    def size(self) -> int:
        return self.checked.size

    @property
    def head(self) -> bytes:
        return self.checked.head

    async def pieces(self, start: int, stop: int) -> AsyncGenerator[bytes, None]:
        for at in range(start - start % PIECE_BYTES, stop, PIECE_BYTES):
            piece = await self.store.piece(self.sha256, self.checked, at // PIECE_BYTES)
            yield piece[max(0, start - at):stop - at]


def _exactly(body: Any, count: int) -> bytes:
    """`count` bytes of an answer, or an error when it ends before."""
    data: bytes = body.read(count)
    if len(data) != count:
        raise BlobBrokenError
    return data


def _validate_key(key: str) -> None:
    """Require a full digest because caller-supplied keys become object addresses."""
    if len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
        raise ValueError("blob key must be a lowercase sha256 hex digest")


__all__ = ["LAST_MODIFIED_RESOLUTION", "RustfsBlobStore"]
