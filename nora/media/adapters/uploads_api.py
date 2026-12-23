"""How a file is sent in on Nora's v1 API, before the message that carries it."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any, cast
from uuid import UUID

from nora.domain.api import Caller, CallerKind, Read
from nora.media.app.file_uploads import FileUploads
from nora.web.v1 import BlobRef, BlobUpload


def file_upload(uploads: FileUploads, *, max_bytes: int) -> BlobUpload:
    """Declare `PUT /v1/files/blobs/{key}`: any file a person may send Nora, up to `max_bytes`."""

    async def _take(
        caller: Caller, key: UUID, sha256: str, pieces: AsyncIterator[bytes],
    ) -> Read[BlobRef]:
        if caller.person_id is None:
            raise ValueError("an upload requires a person caller")
        read = await uploads.take(caller.person_id, key, sha256, pieces)
        blob = read.payload
        return cast("Read[BlobRef]", replace(cast("Any", read), payload=None if blob is None
                    else BlobRef(key=str(key), hash=blob.sha256, media_type=blob.media_type,
                                 size=blob.size, width=blob.width, height=blob.height)))

    return BlobUpload(
        stable_name="file_uploads", callers=frozenset({CallerKind.PERSON}), item_type=BlobRef,
        max_bytes=max_bytes, handler=_take)
