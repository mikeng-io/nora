"""A stored file opened to be sent: every byte was checked before any may leave, and it is given
a piece at a time, so whoever sends it holds one piece and never the file.
"""

from __future__ import annotations

import hashlib
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import dataclass
from typing import Protocol

#: The most of a file that is read, opened and held at once, in bytes.
PIECE_BYTES = 512 * 1024
#: How much of a file's beginning is kept to tell its type from, in bytes.
HEAD_BYTES = 4096
#: How a file read is counted that began and could not be finished, beside the read outcomes.
BROKEN_OFF = "broken_off"


class BlobBrokenError(Exception):
    """The stored bytes are not the ones their key names, or not the ones that were checked."""


class BlobKeyTakenError(Exception):
    """The sender's own key already names another file."""


class CheckedBlob(Protocol):
    """A file whose every byte matched the digest it is stored under."""

    @property
    def sha256(self) -> str: ...

    @property
    def size(self) -> int: ...

    @property
    def head(self) -> bytes:
        """Its first `HEAD_BYTES`, or all of a shorter one."""
        ...

    def pieces(self, start: int, stop: int) -> AsyncGenerator[bytes, None]:
        """The bytes of `[start, stop)`, in order, each read when it is asked for. Raises when
        one can no longer be had as it was checked. Close it when done: it keeps a piece."""
        ...


class CheckedBlobs(Protocol):
    """The store of files, as whoever sends one needs it."""

    async def open(self, *, key: str) -> CheckedBlob | None:
        """Check the whole file under `key`. None when there is none; raises when its bytes
        cannot be had or do not match."""
        ...


class IncomingBlobs(Protocol):
    """The store of files, as whoever takes one in needs it."""

    async def take(self, *, sha256: str, pieces: AsyncIterator[bytes]) -> int:
        """Store what comes under the digest it was promised to have, holding a part at a time;
        its size. `BlobBrokenError` when it is another file; then, and when `pieces` ends in an
        error, nothing is stored."""
        ...

    async def get(self, *, key: str) -> bytes | None: ...

    async def put(self, *, data: bytes) -> str: ...


@dataclass(frozen=True, slots=True)
class HeldBlob:
    """Satisfies `CheckedBlob` for a file small enough to hold whole."""

    data: bytes
    sha256: str

    @classmethod
    def checked(cls, key: str, data: bytes) -> HeldBlob:
        """`data`, or `BlobBrokenError` when it is not what `key` names."""
        if hashlib.sha256(data).hexdigest() != key:
            raise BlobBrokenError
        return cls(data, key)

    @property
    def size(self) -> int:
        return len(self.data)

    @property
    def head(self) -> bytes:
        return self.data[:HEAD_BYTES]

    async def pieces(self, start: int, stop: int) -> AsyncGenerator[bytes, None]:
        for at in range(start, stop, PIECE_BYTES):
            yield self.data[at:min(at + PIECE_BYTES, stop)]
