"""Draws on a camera's picture who is who, before the speech model is given it."""

from __future__ import annotations

import io
from collections.abc import Sequence

from PIL import Image, ImageDraw, ImageFont

from nora.calls.app.page_stream import FaceInView

#: The longest side that is drawn on. A page sends 768; anything far larger is not from one.
_LONGEST = 1024
_KNOWN, _UNKNOWN, _INK = (46, 204, 113), (255, 176, 32), (12, 16, 20)


def marked(jpeg: bytes, faces: Sequence[FaceInView]) -> bytes:
    """The picture with a box round each face: its number and its name, or a question mark."""
    with Image.open(io.BytesIO(jpeg), formats=("JPEG",)) as opened:
        if max(opened.size) > _LONGEST:  # read from its first bytes, before any of it is decoded
            raise ValueError("too large")
        picture = opened.convert("RGB")
    draw = ImageDraw.Draw(picture)
    line = max(2, round(max(picture.size) / 256))
    font = ImageFont.load_default(max(14, round(max(picture.size) / 36)))
    for face in faces:
        left, top, width, height = face.box
        x, y = left * picture.width, top * picture.height
        across, down = x + width * picture.width, y + height * picture.height
        colour = _KNOWN if face.name else _UNKNOWN
        draw.rectangle((x, y, across, down), outline=colour, width=line)
        words = _words(face)
        _, _, wide, tall = draw.textbbox((0, 0), words, font=font)
        tag_top = y - tall - 3 * line if y >= tall + 3 * line else down
        tag_left = min(max(0.0, x), max(0.0, picture.width - wide - 4 * line))
        draw.rectangle((tag_left, tag_top, tag_left + wide + 4 * line, tag_top + tall + 3 * line),
                       fill=colour)
        draw.text((tag_left + 2 * line, tag_top + line), words, font=font, fill=_INK)
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=80)
    return out.getvalue()


def _words(face: FaceInView) -> str:
    """Its number alone where the font has no letters for the name: the words beside it explain."""
    if face.name is None:
        return "?"
    return f"{face.number} {face.name}" if face.name.isascii() else str(face.number)
