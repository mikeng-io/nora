"""The copy of a picture that says nothing of where, when or by what it was taken. It is made once,
when a picture comes in through the portal, and is what Nora has of it."""

from __future__ import annotations

import logging
from io import BytesIO

from PIL import Image, ImageOps

log = logging.getLogger("nora.media.clean_copy")

#: The pictures the library can write again. Any other kind of photo gets no copy.
_FORMATS = ("AVIF", "GIF", "JPEG", "PNG", "WEBP")
#: What the library calls the notes it finds in a picture.
_NOTES = frozenset({"exif", "xmp", "photoshop", "comment"})
#: A larger picture gets no copy: it is held several times over, uncompressed, to make one.
PIXELS_MAX = 60_000_000
#: The same for a moving WebP or AVIF over all its frames, of which few are held at a time. The
#: writers of GIF and PNG hold every frame, so theirs together have the room of one picture.
MOVING_PIXELS_MAX = 200_000_000


def clean_copy(data: bytes) -> bytes | None:
    """The picture written again from its pixels alone, upright, or with all its movement; None
    when that cannot be done, and then nobody but its sender may have it."""
    try:
        with Image.open(BytesIO(data), formats=_FORMATS) as image:
            # What a phone's JPEG may hold after the first picture, for depth or a preview, goes.
            frames = 1 if image.format == "MPO" else getattr(image, "n_frames", 1)
            size = image.width * image.height
            most = MOVING_PIXELS_MAX if image.format in ("WEBP", "AVIF") else PIXELS_MAX
            if size > PIXELS_MAX or size * frames > most:
                return None
            copy = _moving(image) if frames > 1 else _still(image)
        with Image.open(BytesIO(copy), formats=_FORMATS) as written:
            written.load()
            if _NOTES & written.info.keys() or written.getexif() or getattr(written, "text", None):
                return None
            return copy
    except Exception as error:  # noqa: BLE001 — whatever the library makes of it, there is no copy
        log.info("no clean copy of a picture (%s)", type(error).__name__)
        return None


def _still(image: Image.Image) -> bytes:
    upright = ImageOps.exif_transpose(image)
    if upright.mode == "P" or "transparency" in upright.info:
        upright = upright.convert("RGBA")
    upright.info.clear()
    out = BytesIO()
    upright.save(out, "JPEG" if image.format == "MPO" else image.format, quality=95)
    return out.getvalue()


def _lasts(image: Image.Image) -> list[float]:
    """How long each frame is shown, in milliseconds."""
    shown = []
    for frame in range(getattr(image, "n_frames", 1)):
        image.seek(frame)
        image.load()  # some formats say it only then
        shown.append(image.info.get("duration", 0))
    image.seek(0)
    return shown


def _moving(image: Image.Image) -> bytes:
    lasts, out = _lasts(image), BytesIO()
    loop = {"loop": image.info["loop"]} if "loop" in image.info else {}
    image.save(out, image.format, save_all=True, duration=lasts, quality=95, exif=b"", xmp=b"",
               comment=b"", **loop)
    with Image.open(BytesIO(out.getvalue()), formats=_FORMATS) as written:
        again = _lasts(written)
    # Equal neighbours may become one frame, shown as long as both; nothing else may go.
    if len(again) < 2 or abs(sum(again) - sum(lasts)) > len(lasts):
        raise ValueError("the movement was lost")
    return out.getvalue()
