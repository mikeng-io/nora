"""How a card's pictures are read on Nora's v1 API."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, cast

from nora.conversation.app.card_pictures import CardPictureReads
from nora.documents import RASTER_MEDIA_TYPES
from nora.domain.api import Caller, CallerKind, ContractName, Read
from nora.web.v1 import BlobPayload, BlobRoute


def card_pictures_blob_route(reads: CardPictureReads) -> BlobRoute:
    """Declare the bytes of a card's picture. It shares the `files` blob path, so the composition
    root gathers it with that contract's other owners."""

    async def _get(caller: Caller, key: str) -> Read[BlobPayload]:
        if caller.person_id is None:
            raise ValueError("a card's picture requires a person caller")
        read = await reads.open(caller.person_id, key)
        picture = read.payload
        return cast("Read[BlobPayload]", replace(
            cast("Any", read), payload=None if picture is None
            else BlobPayload(media_type=picture.media_type, content=picture.blob)))

    return BlobRoute(
        contract=ContractName.FILES,
        stable_name="card_picture_blobs",
        callers=frozenset({CallerKind.PERSON}),
        media_types=RASTER_MEDIA_TYPES,
        handler=_get,
    )
