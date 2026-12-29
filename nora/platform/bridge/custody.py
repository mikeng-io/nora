"""The files a bridge holds: what people sent, under the bridge's own key, and what Nora is about
to send, under a key of hers. A key names one file for good."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import UTC, datetime
from os.path import realpath
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from nora.domain.api import Caller, Read, ReadOutcome, Scope, ScopeKind
from nora.domain.blobs import BlobBrokenError, BlobKeyTakenError, HeldBlob
from nora.domain.ports import OutboundAttachment
from nora.platform.bridge.contract import FILE_MEDIA_TYPE, MAX_FILE_BYTES, BridgeFiles
from nora.platform.bridge.wire import attachment_key_ok
from nora.web.v1 import BlobPayload, BlobRef

#: In the name of a file that is not whole yet; no key can hold it.
_PART = "#"


def _read(source: str, payload: Any) -> Read[Any]:
    return Read(
        outcome=ReadOutcome.NOTHING_FOUND if payload is None else ReadOutcome.OK, payload=payload,
        observed_at=datetime.now(UTC), source=source, scope=Scope(kind=ScopeKind.INSTALLATION))


def _checked(path: Path) -> HeldBlob | None:
    if not path.is_file():
        return None
    data = path.read_bytes()
    return HeldBlob(data, hashlib.sha256(data).hexdigest())


def attached_file(asked: Mapping[str, Any], path: Path) -> OutboundAttachment:
    return OutboundAttachment(
        content=path.read_bytes(), media_type=str(asked.get("media_type") or FILE_MEDIA_TYPE),
        filename=str(asked.get("file_name") or "attachment"))


class Custody:
    """One folder of files, or none at all for a platform whose bridge takes no files."""

    def __init__(
        self, directory: Path | None, *, source: str, max_bytes: int = MAX_FILE_BYTES,
    ) -> None:
        self._directory, self._source, self._max_bytes = directory, source, max_bytes

    def files(self) -> BridgeFiles:
        """What the contract serves of it."""
        return BridgeFiles(self.read, self.take, self._max_bytes)

    def path(self, key: str) -> Path | None:
        """Where the file under `key` is, None for a word that is no key."""
        if self._directory is None or not attachment_key_ok(key):
            return None
        root = realpath(self._directory) + "/"
        found = realpath(root + key)
        return Path(found) if found.startswith(root) else None

    def files_of(self, attachments: Sequence[Mapping[str, Any]]) -> list[Path] | str:
        """Where the files of one send are, or why it is refused, before any is read: they go in
        one request, so together they may be no larger than one file."""
        if any(a.get("animated") for a in attachments):
            return "unsupported"  # neither Signal nor Discord can be told to play a video so
        found = [self.path(str(a.get("key") or "")) for a in attachments]
        there = [path for path in found if path is not None and path.is_file()]
        if len(there) < len(found):
            return "attachment_missing"
        if sum(path.stat().st_size for path in there) > self._max_bytes:
            return "files_too_large"
        return there

    async def read(self, _caller: Caller, key: str) -> Read[BlobPayload]:
        path = self.path(key)
        held = None if path is None else await asyncio.to_thread(_checked, path)
        return _read(self._source, None if held is None else BlobPayload(
            media_type=FILE_MEDIA_TYPE, content=held))

    async def take(
        self, _caller: Caller, key: UUID, sha256: str, pieces: AsyncIterator[bytes],
    ) -> Read[BlobRef]:
        """Hold a file once all of it came and is what it was promised to be."""
        path = self.path(str(key))
        if path is None or self._directory is None:
            return _read(self._source, None)
        await asyncio.to_thread(self._directory.mkdir, parents=True, exist_ok=True)
        partly, digest, size = path.with_name(f"{key}{_PART}{uuid4().hex}"), hashlib.sha256(), 0
        try:
            with partly.open("wb") as file:
                async for piece in pieces:
                    digest.update(piece)
                    size += len(piece)
                    await asyncio.to_thread(file.write, piece)
            if digest.hexdigest() != sha256:
                raise BlobBrokenError
            held = await asyncio.to_thread(_checked, path)
            if held is not None and held.sha256 != sha256:
                raise BlobKeyTakenError
            partly.replace(path)
        finally:
            partly.unlink(missing_ok=True)
        return _read(self._source, BlobRef(
            key=str(key), hash=sha256, media_type=FILE_MEDIA_TYPE, size=size))
