"""Strip personal image metadata before hashing so custody keys describe sanitized bytes. Images
only: audio, video and documents keep their embedded metadata. Never raises: an image Pillow cannot
decode keeps its original bytes."""

from __future__ import annotations

import logging
from io import BytesIO

from PIL import Image

from nora.domain.media import PICTURE_NOTES

log = logging.getLogger("nora.ingest.exif")

#: The kinds whose further frames are movement; in a phone's MPO they are a preview or depth.
_MOVING = frozenset({"GIF", "PNG", "WEBP"})
#: What a file holds when it has notes that may say where it was made, and by what. Looked for in
#: its bytes, because the library does not tell of every one in a moving picture.
_TELLING = tuple(mark for kind in ("image/png", "image/webp", "image/gif")
                 for mark in PICTURE_NOTES[kind])
_ORIENTATION = 0x0112
#: What makes a picture upright, by its orientation tag.
_TURNS = {
    2: Image.Transpose.FLIP_LEFT_RIGHT, 3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM, 5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270, 7: Image.Transpose.TRANSVERSE, 8: Image.Transpose.ROTATE_90,
}


def _turn(img: Image.Image) -> Image.Transpose | None:
    """How to turn it upright; notes too damaged to read must not keep the rest of them in it."""
    try:
        return _TURNS.get(img.getexif().get(_ORIENTATION, 1))
    except Exception:  # noqa: BLE001 - whatever the library makes of them, it is held unturned
        return None


def upright(img: Image.Image) -> Image.Image:
    """The pixels of a picture alone, turned as its orientation tag says, with its colours and what
    is seen through it. Any copy of a picture is made of this."""
    img.load()  # A TIFF turns itself here, and its tag then says so.
    # The orientation tag goes with the rest, so the pixels are turned as it says first.
    turn = _turn(img)
    # A palette is not copied with the pixels, nor which colour is transparent.
    see_through = "transparency" in img.info and img.mode in ("1", "L", "RGB")
    shown = img.convert("RGBA") if img.mode == "P" or see_through else img
    if turn is not None:
        shown = shown.transpose(turn)
    # Copy pixels into a fresh image so metadata cannot survive through the original info
    # dictionary.
    clean = Image.new(shown.mode, shown.size)
    clean.paste(shown)
    return clean


def strip_exif(data: bytes, media_type: str) -> bytes:
    """Use the resolved media type and preserve non-images or unreadable data unchanged. Published
    sticker art bypasses re-encoding to preserve animation, and so does a moving picture
    without such notes; one with them keeps its first frame alone."""
    if not media_type.startswith("image/"):
        return data
    try:
        with Image.open(BytesIO(data)) as img:
            fmt = img.format
            img.load()
            moving = fmt in _MOVING and getattr(img, "n_frames", 1) > 1
            if moving and not any(mark in data for mark in _TELLING):
                return data
            out = BytesIO()
            upright(img).save(out, format=fmt)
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
