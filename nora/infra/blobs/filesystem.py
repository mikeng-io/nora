"""Store encrypted blobs under sharded plaintext hashes so local ingestion does not depend on a
separate object service. The cipher is required: there is no plaintext-on-disk mode. Writes are
atomic: a temp file in the same directory, then os.replace, atomic only within a filesystem.
Every file call runs in a worker thread: a 100 MiB video write would otherwise stall the loop.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from nora.domain.ports import BlobDeletion
from nora.infra.blobs.cipher import BlobCipher

#: The suffix of a file `delete` has set aside while it decides.
_ASIDE = ".deleting"


class FilesystemBlobStore:
    """Satisfies `nora.domain.ports.BlobStore`."""

    def __init__(
        self, root: Path, *, cipher: BlobCipher, clock: Callable[[], float] = time.time,
    ) -> None:
        self._root = Path(root)
        self._cipher = cipher
        # What `delete` measures a file's idle time against (seconds, the
        # epoch `st_mtime` uses); a test moves it instead of sleeping.
        self._clock = clock
        self._recovered = False
        self._recovering = threading.Lock()

    def _recover(self) -> None:
        """Recover renamed blobs before first use because crashes can interrupt deletion."""
        with self._recovering:
            if self._recovered:
                return
            for aside in self._root.glob(f"??/.*{_ASIDE}"):
                blob = aside.with_name(aside.name[1:].split(".", 1)[0])
                if blob.exists():
                    aside.unlink(missing_ok=True)
                else:
                    os.replace(aside, blob)
            self._recovered = True

    def _path_for(self, key: str) -> Path:
        """Validate the full digest before path construction because keys can be untrusted."""
        if len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
            raise ValueError("blob key must be a lowercase sha256 hex digest")
        return self._root / key[:2] / key[2:]

    async def put(self, *, data: bytes) -> str:
        """Hash plaintext for stable identity. Encrypt and write off the event loop because
        large videos can block other work.
        """
        key = hashlib.sha256(data).hexdigest()
        await asyncio.to_thread(self._write, key, data)
        return key

    def _write(self, key: str, data: bytes) -> None:
        self._recover()
        path = self._path_for(key)
        # Never rewrite: a reader never sees a truncated file and the nonce is never reused.
        if path.exists():
            try:
                # mtime is the last put delete reads: fresh bytes outlive the write of their row.
                os.utime(path)
                return
            except FileNotFoundError:
                pass  # a deletion took it between the two calls: write it again
        sealed = self._cipher.seal(data)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        try:
            tmp.write_bytes(sealed)
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)

    async def has(self, *, key: str) -> bool:
        """Whether there is a file under `key`; nothing is recovered first, so nothing changes."""
        return await asyncio.to_thread(self._path_for(key).exists)

    async def get(self, *, key: str) -> bytes | None:
        """Return None only for absent bytes. Propagate disk and permission failures so callers
        cannot mistake an outage for absence.
        """
        return await asyncio.to_thread(self._read, key)

    def _read(self, key: str) -> bytes | None:
        self._recover()
        path = self._path_for(key)
        if not path.exists():
            return None
        # Authentication failure must propagate because unverifiable ciphertext is different
        # from a missing file.
        return self._cipher.open(path.read_bytes())

    async def delete(self, *, key: str, idle_seconds: float) -> BlobDeletion:
        """Callers must check shared references first. Rename before checking age so a
        concurrent put either refreshes the saved file or creates another. Restore recent blobs.
        """
        return await asyncio.to_thread(self._delete, key, idle_seconds)

    def _delete(self, key: str, idle_seconds: float) -> BlobDeletion:
        self._recover()
        path = self._path_for(key)
        aside = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}{_ASIDE}")
        try:
            os.rename(path, aside)
        except FileNotFoundError:
            return "absent"
        if self._clock() - aside.stat().st_mtime < idle_seconds:
            if path.exists():
                aside.unlink()  # a `put` wrote the same bytes again meanwhile
            else:
                os.replace(aside, path)
            return "kept"
        aside.unlink()
        return "deleted"
