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
    "audio/aac", "audio/webm", "audio/x-m4a", "image/avif", "image/heic", "image/tiff",
    "video/quicktime")

_KINDS: dict[str, FileKind] = {"image": "image", "video": "video", "audio": "audio"}
_SHA256_CHARS = 64
_HEX = frozenset("0123456789abcdef")
#: How a line is registered: under this, and a digest.
_ITEM = "item:"


def shown_type(recorded: str) -> str:
    """The type a file is listed and sent as; one that is not declared is a file of no type."""
    return recorded if recorded in LINE_MEDIA_TYPES else OPAQUE


def line_digest(graph_id: str | None) -> str | None:
    """The digest a line is registered under; None for one that is not registered."""
    return graph_id.removeprefix(_ITEM) if graph_id and _is_digest(
        graph_id.removeprefix(_ITEM)) else None


def _is_digest(text: object) -> bool:
    return isinstance(text, str) and len(text) == _SHA256_CHARS and set(text) <= _HEX


def file_id(line: str, position: int) -> str:
    """The id of the file at `position`, from 1, among all that were sent with the line of digest
    `line`: the same one `files/attachments` gives it."""
    return encode_cursor({"v": 1, "a": line, "n": position})


def encode_file_key(line: str, position: int, sha256: str) -> str:
    """An opaque key naming a line, one file of it and its content. It grants nothing."""
    return encode_cursor({"v": 1, "l": line, "n": position, "h": sha256})


def decode_file_key(token: str) -> tuple[str, int, str] | None:
    """`(line, position, sha256)` for a well-formed key of a line's file, else None."""
    try:
        data = decode_cursor(token)
    except InvalidCursorError:
        return None
    if set(data) != {"v", "l", "n", "h"} or type(data["v"]) is not int or data["v"] != 1:
        return None
    line, position, sha256 = data["l"], data["n"], data["h"]
    if type(position) is not int or not 0 < position < 2**31:
        return None
    return (line, position, sha256) if _is_digest(line) and _is_digest(sha256) else None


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
