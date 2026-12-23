"""The in-memory blob store."""

from __future__ import annotations

import hashlib
import time
from collections.abc import AsyncIterator, Awaitable, Callable

from nora.domain.blobs import BlobBrokenError, CheckedBlob, HeldBlob
from nora.domain.ports import BlobDeletion


class FakeBlobStore:
    """Hash bytes for deduplication, verification and handles. Simulate disk refusal to check
    failure accounting and handle-free audit. Timestamp every put in seconds to match file mtime.
    Run before_delete before the idle check to model competing writes."""

    def __init__(
        self, *, fail_on_put: bool = False, clock: Callable[[], float] = time.time,
        before_delete: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self.blobs: dict[str, bytes] = {}
        self.put_at: dict[str, float] = {}
        self.fail_on_put = fail_on_put
        self.puts = 0
        self.deletes = 0
        self._clock = clock
        self._before_delete = before_delete

    async def put(self, *, data: bytes) -> str:
        if self.fail_on_put:
            raise OSError("no space left on device")
        self.puts += 1
        key = hashlib.sha256(data).hexdigest()
        self.blobs.setdefault(key, data)
        self.put_at[key] = self._clock()
        return key

    async def take(self, *, sha256: str, pieces: AsyncIterator[bytes]) -> int:
        data = b"".join([piece async for piece in pieces])
        if hashlib.sha256(data).hexdigest() != sha256:
            raise BlobBrokenError
        await self.put(data=data)
        return len(data)

    async def get(self, *, key: str) -> bytes | None:
        if len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
            raise ValueError("blob key must be a lowercase sha256 hex digest")
        return self.blobs.get(key)

    async def open(self, *, key: str) -> CheckedBlob | None:
        data = await self.get(key=key)
        return None if data is None else HeldBlob.checked(key, data)

    async def delete(self, *, key: str, idle_seconds: float) -> BlobDeletion:
        if len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
            raise ValueError("blob key must be a lowercase sha256 hex digest")
        if self._before_delete is not None:
            await self._before_delete(key)
        if key not in self.blobs:
            return "absent"
        if self._clock() - self.put_at.get(key, float("-inf")) < idle_seconds:
            return "kept"
        self.deletes += 1
        del self.blobs[key]
        return "deleted"
