"""Write encrypted bytes under plaintext hashes. Use a fresh nonce per write and skip existence
probes because a separate HEAD introduces a race.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from botocore.exceptions import ClientError

from nora.domain.ports import BlobDeletion
from nora.infra.blobs.cipher import BlobCipher

if TYPE_CHECKING:
    from mypy_boto3_s3.client import S3Client


#: How finely an object's `LastModified` is stamped: whole seconds, rounded
#: down (the HTTP date `HEAD` returns). An object stamped `T` was put at some
#: moment in `[T, T + 1 s)`.
LAST_MODIFIED_RESOLUTION = timedelta(seconds=1)


class RustfsBlobStore:
    """Satisfies `nora.domain.ports.BlobStore` against a real `boto3` S3
    client and bucket (RustFS)."""

    def __init__(
        self, *, s3_client: S3Client, bucket: str, cipher: BlobCipher,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._s3 = s3_client
        self._bucket = bucket
        self._cipher = cipher
        self._clock = clock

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
        key = hashlib.sha256(data).hexdigest()
        sealed = self._cipher.seal(data)
        await asyncio.to_thread(self._put_object, key, sealed)
        return key

    def _put_object(self, key: str, sealed: bytes) -> None:
        self._s3.put_object(Bucket=self._bucket, Key=key, Body=sealed)

    async def get(self, *, key: str) -> bytes | None:
        """Only a missing object yields None. Propagate transport and authentication errors
        because they cannot establish absence.
        """
        _validate_key(key)
        sealed = await asyncio.to_thread(self._get_object, key)
        if sealed is None:
            return None
        return self._cipher.open(sealed)

    def _get_object(self, key: str) -> bytes | None:
        try:
            response = self._s3.get_object(Bucket=self._bucket, Key=key)
        except self._s3.exceptions.NoSuchKey:
            return None
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code")
            if code in ("NoSuchKey", "404"):
                return None
            raise
        return response["Body"].read()

    async def delete(self, *, key: str, idle_seconds: float) -> BlobDeletion:
        """Delete idle objects conditionally on the observed ETag because a concurrent put
        refreshes LastModified and changes ciphertext under a fresh nonce.
        """
        _validate_key(key)
        return await asyncio.to_thread(self._delete_object, key, idle_seconds)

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


def _validate_key(key: str) -> None:
    """Require a full digest because caller-supplied keys become object addresses."""
    if len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
        raise ValueError("blob key must be a lowercase sha256 hex digest")


__all__ = ["LAST_MODIFIED_RESOLUTION", "RustfsBlobStore"]
