"""Small async stream operations shared by infrastructure and platform code."""

from __future__ import annotations

from typing import Protocol


class ReadableStream(Protocol):
    async def read(self, n: int = -1) -> bytes: ...


async def read_limited(stream: ReadableStream, limit: int) -> bytes:
    """Read through EOF or the first byte beyond ``limit`` without truncating."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await stream.read(65536)
        if not chunk:
            break
        total += len(chunk)
        chunks.append(chunk)
        if total > limit:
            break
    return b"".join(chunks)
