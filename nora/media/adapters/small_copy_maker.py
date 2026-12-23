"""Shrinks a picture with Pillow, or a still ffmpeg cuts from a video, in threads of its own."""

from __future__ import annotations

from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError

from nora.infra.blocking import NoThreadFreeError, RunBlocking
from nora.infra.vision.preprocess import FrameExtractionError, extract_frame, probe_duration
from nora.media.domain.small_copies import (
    LONG_SIDE,
    MOST_PICTURE_BYTES,
    MOST_PIXELS,
    MOST_VIDEO_BYTES,
    CannotBeMadeError,
    MadeCopy,
    MakersBusyError,
)

_FORMATS = ("JPEG", "PNG", "GIF", "WEBP")
_QUALITY = 80
#: Where a video's still is taken, in seconds: the first frames are often black.
_STILL_AT = 1.0
_ORIENTATION = 0x0112
#: The orientations that swap width and height.
_ON_ITS_SIDE = (5, 6, 7, 8)


def shrink(data: bytes, *, seconds: float | None = None) -> MadeCopy:
    """The small copy of one still: upright, as WebP, with nothing but its pixels."""
    size: tuple[int, int] | None = None
    try:
        with Image.open(BytesIO(data), formats=_FORMATS) as image:
            # Known from the header, before a pixel is decoded.
            too_many = image.width * image.height > MOST_PIXELS
            # A PNG is decoded whole to say how it is turned, so one that large stays unmeasured.
            if not (too_many and image.format == "PNG"):
                on_its_side = image.getexif().get(_ORIENTATION) in _ON_ITS_SIDE
                size = image.size[::-1] if on_its_side else image.size
            if size is None or too_many:
                raise CannotBeMadeError(size)
            mode = "RGBA" if image.has_transparency_data else "RGB"
            # A JPEG shrinks while it is decoded, but only as the object that was opened.
            still = image if image.format == "JPEG" else image.convert(mode)
            still.thumbnail((LONG_SIDE, LONG_SIDE), Image.Resampling.LANCZOS)
            still = ImageOps.exif_transpose(still)
            # ponytail: a wide colour profile is dropped, not converted, so its colours look duller.
            clean = Image.new(mode, still.size)
            clean.paste(still.convert(mode))
            out = BytesIO()
            clean.save(out, format="WEBP", quality=_QUALITY)
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError,
            SyntaxError) as exc:
        raise CannotBeMadeError(size) from exc
    return MadeCopy(out.getvalue(), *clean.size, *size, seconds)


class SmallCopyThreads:
    """Satisfies `SmallCopyMaker`; `run` holds the few threads it may use."""

    def __init__(self, run: RunBlocking) -> None:
        self._run = run

    async def make(self, data: bytes, *, video: bool) -> MadeCopy:
        if len(data) > (MOST_VIDEO_BYTES if video else MOST_PICTURE_BYTES):
            raise CannotBeMadeError
        seconds = None
        if video:
            seconds = await probe_duration(data)
            try:
                data = await extract_frame(data, min(_STILL_AT, (seconds or 0.0) / 2))
            except FrameExtractionError as exc:
                if exc.input_fault:
                    raise CannotBeMadeError from exc
                raise
        try:
            return await self._run(shrink, data, seconds=seconds)
        except NoThreadFreeError as exc:
            raise MakersBusyError from exc
