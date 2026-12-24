"""How the bytes of a direct line's file are read on Nora's v1 API."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, cast

from nora.conversation.app.line_files import LineFileReads
from nora.conversation.domain.line_files import LINE_MEDIA_TYPES
from nora.domain.api import Caller, CallerKind, ContractName, Read
from nora.web.v1 import BlobPayload, BlobRoute


def line_files_blob_route(reads: LineFileReads) -> BlobRoute:
    """Declare the bytes of a direct line's file. It shares the `files` blob path, so the
    composition root gathers it with that contract's other owners."""

    async def _get(caller: Caller, key: str) -> Read[BlobPayload]:
        if caller.person_id is None:
            raise ValueError("a line's file requires a person caller")
        read = await reads.open(caller.person_id, key)
        file = read.payload
        return cast("Read[BlobPayload]", replace(cast("Any", read), payload=None if file is None
                    else BlobPayload(media_type=file.media_type, content=file.blob,
                                     filename=file.filename, attachment=not file.inline,
                                     name=file.name)))

    return BlobRoute(
        contract=ContractName.FILES,
        stable_name="line_file_blobs",
        callers=frozenset({CallerKind.PERSON}),
        media_types=LINE_MEDIA_TYPES,
        handler=_get,
    )
