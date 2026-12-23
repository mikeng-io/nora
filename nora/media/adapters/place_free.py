"""Nora's own view of custody. A photo sent in the portal is kept as it came, with the place its
camera wrote into it, for its sender alone; what Nora reads, shows a model or sends on is the
picture without it. Photos from the platforms were stripped before they were kept."""

from __future__ import annotations

import asyncio
from io import BytesIO
from typing import Any

from PIL import Image, ImageOps

from nora.domain.computer_exports import sniff_export_head
from nora.domain.ports import BlobStore

#: What announces a camera's or an editor's notes, in the pictures browsers show.
_NOTES = (b"Exif\x00\x00", b"eXIf", b"EXIF", b"xmpmeta", b"8BIM")
#: Pictures the sniffer names other than by `image/`, and that this library cannot open.
_STILL_BRANDS = (b"heic", b"heix", b"mif1", b"heif", b"avif", b"avis")


class NotCleanableError(RuntimeError):
    """A picture says where it was taken, and cannot be written again without that."""


def without_place(data: bytes) -> bytes:
    """The picture without its camera's notes and turned the way they say; anything else, and a
    picture with none, as it is. A moving picture with notes becomes its first frame. Raises when a
    picture with notes cannot be written again."""
    still = data[4:8] == b"ftyp" and data[8:12] in _STILL_BRANDS
    if not still and not (sniff_export_head(data) or "").startswith("image/"):
        return data
    if not any(mark in data for mark in _NOTES):
        return data
    try:
        with Image.open(BytesIO(data)) as image:
            kept = "JPEG" if image.format == "MPO" else image.format
            upright = ImageOps.exif_transpose(image)
            if upright.mode == "P":
                upright = upright.convert("RGBA")
            # Copied into a new picture: nothing the file said beside its pixels comes along.
            clean = Image.new(upright.mode, upright.size)
            clean.paste(upright)
            out = BytesIO()
            clean.save(out, format=kept, quality=95)
            return out.getvalue()
    except Exception as error:  # noqa: BLE001 — whatever the library makes of it, not cleaned
        raise NotCleanableError(type(error).__name__) from None


class PlaceFreeBlobs:
    """A blob store whose `get` gives pictures without the place in them; the rest is the store."""

    def __init__(self, blobs: BlobStore) -> None:
        self._blobs = blobs

    def __getattr__(self, name: str) -> Any:
        return getattr(self._blobs, name)

    async def put(self, *, data: bytes) -> str:
        return await self._blobs.put(data=data)

    async def get(self, *, key: str) -> bytes | None:
        data = await self._blobs.get(key=key)
        return await asyncio.to_thread(without_place, data) if data else data

    async def delete(self, *, key: str, idle_seconds: float) -> Any:
        return await self._blobs.delete(key=key, idle_seconds=idle_seconds)
