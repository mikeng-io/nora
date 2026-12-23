"""Strip personal image metadata before hashing so custody keys describe sanitized bytes. Images
only: audio, video and documents keep their embedded metadata. Never raises: an image Pillow cannot
decode keeps its original bytes."""

from __future__ import annotations

import logging
from io import BytesIO

from PIL import Image, ImageOps

log = logging.getLogger("nora.ingest.exif")

#: The kinds whose further frames are movement; in a phone's MPO they are a preview or depth.
_MOVING = frozenset({"GIF", "PNG", "WEBP"})


def strip_exif(data: bytes, media_type: str) -> bytes:
    """Use the resolved media type and preserve non-images or unreadable data unchanged. Published
    sticker art bypasses re-encoding to preserve animation, and so does any moving picture here."""
    if not media_type.startswith("image/"):
        return data
    try:
        with Image.open(BytesIO(data)) as img:
            fmt = img.format
            if fmt in _MOVING and getattr(img, "n_frames", 1) > 1:
                return data
            # The orientation tag goes with the rest, so the pixels are turned as it says first.
            upright = ImageOps.exif_transpose(img)
            if upright.mode == "P" or "transparency" in upright.info:
                upright = upright.convert("RGBA")  # A palette is not copied with the pixels.
            # Copy pixels into a fresh image so metadata cannot survive through the original info
            # dictionary.
            clean = Image.new(upright.mode, upright.size)
            clean.paste(upright)
            out = BytesIO()
            clean.save(out, format=fmt)
            return out.getvalue()
    except Exception:                                              # noqa: BLE001
        # Blind and narrow on purpose: any decode/encode failure is the same
        # answer — keep the original bytes so the attachment is still held
        # (encrypted), rather than dropping custody over a metadata nicety.
        log.warning(
            "could not strip metadata from a %s attachment; storing it unstripped "
            "(still encrypted at rest) — see nora/ingest/exif.py",
            media_type,
        )
        return data
