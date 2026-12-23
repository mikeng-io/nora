"""The files of a direct line as its reader sees them: the key their bytes are read by, and what
kind of thing each is."""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal

from nora.domain.api import InvalidCursorError, decode_cursor, encode_cursor
from nora.domain.computer_exports import EXPORT_MEDIA_TYPES, OPAQUE, is_inline
from nora.domain.media import MediaBlob, label_from_media_type, placeholders_in

#: What a file is to whoever looks at it. `voice` was spoken into a client; every `file` is only
#: ever a download.
FileKind = Literal["image", "video", "audio", "voice", "file"]

#: Every type a line's file is listed and sent as. What a browser would run is none of them.
LINE_MEDIA_TYPES: tuple[str, ...] = (
    *(told for told in EXPORT_MEDIA_TYPES if told != "image/svg+xml"),
    "audio/webm", "image/avif", "image/heic", "image/tiff")

_KINDS: dict[str, FileKind] = {"image": "image", "video": "video", "audio": "audio"}
_SHA256_CHARS = 64
_HEX = frozenset("0123456789abcdef")


def shown_type(recorded: str) -> str:
    """The type a file is listed and sent as; one that is not declared is a file of no type."""
    return recorded if recorded in LINE_MEDIA_TYPES else OPAQUE


def file_id(row_id: int, position: int) -> str:
    """The id of the file at `position`, from 1, among those line `row_id` carries: the same one
    `files/attachments` gives it."""
    return encode_cursor({"v": 1, "a": row_id, "n": position})


def encode_file_key(row_id: int, position: int, sha256: str) -> str:
    """An opaque key naming a line, one file of it and its content. It grants nothing."""
    return encode_cursor({"v": 1, "l": row_id, "n": position, "h": sha256})


def decode_file_key(token: str) -> tuple[int, int, str] | None:
    """`(row_id, position, sha256)` for a well-formed key of a line's file, else None."""
    try:
        data = decode_cursor(token)
    except InvalidCursorError:
        return None
    if set(data) != {"v", "l", "n", "h"} or type(data["v"]) is not int or data["v"] != 1:
        return None
    row_id, position, sha256 = data["l"], data["n"], data["h"]
    if any(type(number) is not int or not 0 < number < 2**31 for number in (row_id, position)):
        return None
    if not isinstance(sha256, str) or len(sha256) != _SHA256_CHARS or not set(sha256) <= _HEX:
        return None
    return row_id, position, sha256


def is_line_file_key(token: str) -> bool:
    """Whether `token` is shaped as the key of a line's file, so its owner answers for it."""
    return decode_file_key(token) is not None


def kinds_of(body: str) -> Callable[[MediaBlob], FileKind]:
    """What each file of a line is: a voice note by the line's own mark of it, any other by its
    shown type, and a file when no browser may show it in place."""
    spoken = {handle for label, handle in placeholders_in(body) if label == "voice note"}

    def _kind(blob: MediaBlob) -> FileKind:
        if not is_inline(shown_type(blob.media_type)):
            return "file"
        kind = _KINDS.get(label_from_media_type(blob.media_type), "file")
        return "voice" if kind == "audio" and blob.handle in spoken else kind

    return _kind
