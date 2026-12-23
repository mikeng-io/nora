"""The public door's own look at a picture somebody opened: one at a time, with only that picture
held, so that the naming beside Nora keeps the face recogniser. Nothing is kept of it."""

from __future__ import annotations

import asyncio
import contextlib
import logging

from nora.domain.blobs import CheckedBlobs
from nora.domain.faces import FaceFinder, FaceResult
from nora.media.domain.gallery import PostMedium

log = logging.getLogger("nora.media.gallery")

#: How long a read waits for its turn before it answers without a look.
WAIT_SECONDS = 3.0
#: How long the bytes may take to be read.
BYTES_SECONDS = 10.0
#: The recogniser works on after it ran out of time; so long no other picture is sent to it.
REST_SECONDS = 30.0
#: The most the recogniser takes.
MOST_BYTES = 25 * 1024 * 1024


class OneLook:
    def __init__(
        self, *, finder: FaceFinder, blobs: CheckedBlobs, wait_seconds: float = WAIT_SECONDS,
        rest_seconds: float = REST_SECONDS,
    ) -> None:
        self._finder = finder
        self._blobs = blobs
        self._wait = wait_seconds
        self._rest = rest_seconds
        self._turn = asyncio.Lock()
        #: Held while it runs: a task nothing refers to may be dropped, and its turn never end.
        self._looking: asyncio.Task[FaceResult | None] | None = None

    async def at(self, medium: PostMedium) -> FaceResult | None:
        """The faces of one picture, or None when it was not looked at. It never tries again."""
        if medium.is_video:
            return None
        try:
            async with asyncio.timeout(self._wait):
                await self._turn.acquire()
        except TimeoutError:
            return None
        # Whoever asked may leave; the turn ends only when the recogniser is done with it.
        self._looking = asyncio.create_task(self._look(medium.sha256))
        return await asyncio.shield(self._looking)

    async def _look(self, sha256: str) -> FaceResult | None:
        found = None
        try:
            data = await self._bytes(sha256)
            found = None if data is None else await self._finder.find_faces(data)
        except Exception as exc:  # noqa: BLE001 - not looked at; the message may name the picture
            log.warning("files.media: a picture was not looked at: %s", type(exc).__name__)
        finally:
            self._looking = None  # What was found is forgotten with the request.
            if found is not None and found.reason == "timeout":
                asyncio.get_running_loop().call_later(self._rest, self._turn.release)
            else:
                self._turn.release()
        return None if found is None or found.status == "unavailable" else found

    async def _bytes(self, sha256: str) -> bytes | None:
        async with asyncio.timeout(BYTES_SECONDS):
            blob = await self._blobs.open(key=sha256)
            if blob is None or blob.size > MOST_BYTES:
                return None
            async with contextlib.aclosing(blob.pieces(0, blob.size)) as pieces:
                return b"".join([piece async for piece in pieces])
