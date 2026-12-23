"""Verify type, size and digest from the bytes because the VM cannot vouch for its files. Reject
HTML and never publish SVG links because SVG can carry script. Only plain text takes its subtype
from a path. Check membership in the query that reads the file so leaving a room revokes access.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Protocol, runtime_checkable
from uuid import UUID

from nora.domain.computer_events import ensure_utc_event
from nora.domain.documents import RoomKey
from nora.domain.media import sniff_media_type

__all__ = [
    "ARTIFACT_ID_CHARS",
    "DESTINATIONS",
    "EXPORT_MEDIA_TYPES",
    "INLINE_TYPES",
    "NEVER_EXPORTED",
    "NOT_AS_LINK",
    "OPAQUE",
    "SHARED_DESTINATIONS",
    "ComputerExport",
    "ComputerExportStore",
    "SharedPage",
    "download_name",
    "export_ref",
    "is_artifact_id",
    "is_inline",
    "mint_artifact_id",
    "normalise_export",
    "own_file_name",
    "safe_file_name",
    "sniff_export_head",
    "sniff_export_type",
]

#: Where an export goes (`ComputerExport.destination`): a portal link, an
#: attachment in the room, or Nora's own blob store.
DESTINATIONS: frozenset[str] = frozenset({"link", "chat", "keep"})

#: Only exports sent to a room are visible in Artifacts. Kept files stay private.
SHARED_DESTINATIONS: tuple[str, ...] = ("chat", "link")

#: A link's `artifact_id`: 12 lower-case hex characters, the document
#: handle's shape (`nora.domain.documents.DOCUMENT_HANDLE_CHARS`), random.
ARTIFACT_ID_CHARS = 12
_ARTIFACT_ID = re.compile(r"[0-9a-f]{12}")

#: What a file nothing else recognises leaves as: the portal serves it with
#: `nosniff` as a download (`nora.web.artifacts`), so it is inert there.
OPAQUE = "application/octet-stream"

#: The one media type that never leaves: a page is the document path's.
NEVER_EXPORTED: frozenset[str] = frozenset({"text/html"})

#: Magic numbers past the ones `sniff_media_type` reads, checked in order.
#: Each is a format definition, matched on the leading bytes only.
_BINARY_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"%PDF-", "application/pdf"),
    (b"OggS", "audio/ogg"),
    (b"fLaC", "audio/flac"),
    (b"\x1aE\xdf\xa3", "video/webm"),
    (b"PK\x03\x04", "application/zip"),
    (b"PK\x05\x06", "application/zip"),
    (b"\x1f\x8b", "application/gzip"),
    (b"7z\xbc\xaf\x27\x1c", "application/x-7z-compressed"),
)

#: SVG can execute scripts, so allow attachments and private storage but refuse public links.
#: ponytail: made when Drop served links inline; the portal attaches every SVG, so this could
#: lift, and it stays until someone asks for an SVG link.
NOT_AS_LINK: frozenset[str] = frozenset({"image/svg+xml"})


#: The types a browser may display in place. Everything else is a download.
INLINE_TYPES: frozenset[str] = frozenset(
    {"image/png", "image/jpeg", "image/gif", "image/webp"}
)
_INLINE_PREFIXES = ("audio/", "video/")

#: What a download file name may hold: anything else becomes `_`.
_UNSAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")
_NAME_CHARS = 120
_SUFFIX_CHARS = 16


def is_inline(media_type: str) -> bool:
    """Whether a file of `media_type` may display in the browser rather than download."""
    return media_type in INLINE_TYPES or media_type.startswith(_INLINE_PREFIXES)


def mint_artifact_id() -> str:
    """A new link's `artifact_id`: 48 random bits as 12 hex characters. The
    caller checks `for_artifact` is None before using it, so a collision is a
    second draw, never two rooms sharing one id."""
    return uuid.uuid4().hex[:ARTIFACT_ID_CHARS]


def is_artifact_id(text: str) -> bool:
    """Whether `text` is exactly an `artifact_id` this build mints. The one
    check a portal handle passes before it reaches a query."""
    return _ARTIFACT_ID.fullmatch(text) is not None

#: How far into a text file the markup checks look: the standard's own
#: "resource header" is 1445 bytes; this reads a little more, in characters.
_HEAD_CHARS = 2048

#: WHATWG HTML signatures ignore case and leading whitespace. A tag requires a space or closing
#: angle bracket, but a comment opener stands alone.
_HTML_OPENINGS: tuple[str, ...] = (
    "<!doctype html", "<html", "<head", "<script", "<iframe", "<h1", "<div",
    "<font", "<table", "<a", "<style", "<title", "<b", "<body", "<br", "<p",
)

#: The text subtypes the NAME may choose between, and only once the bytes
#: said plain text: all three are inert.
_TEXT_BY_SUFFIX: dict[str, str] = {
    ".csv": "text/csv",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
}


def _looks_like_html(head: str) -> bool:
    lowered = head.lower()
    if lowered.startswith("<!--"):
        return True
    for opening in _HTML_OPENINGS:
        if lowered.startswith(opening):
            after = lowered[len(opening):len(opening) + 1]
            if after in (" ", ">", "\t", "\n", "\r", "\f"):
                return True
    return False


def _looks_like_svg(head: str) -> bool:
    lowered = head.lower()
    if lowered.startswith("<svg"):
        return True
    if lowered.startswith("<?xml"):
        # The root element, past the declaration and any comment or doctype.
        return "<svg" in lowered
    return False


def _as_text(data: bytes) -> str | None:
    """Accept NUL-free UTF-8 or BOM-marked UTF-16, including Excel Unicode Text."""
    codec = "utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8"
    try:
        text = data.decode(codec)
    except UnicodeDecodeError:
        return None
    return None if "\x00" in text else text


def _is_mpeg_frame(data: bytes) -> bool:
    """Check MPEG sync, layer and bitrate after text because a UTF-16 BOM resembles frame sync."""
    return (len(data) > 2 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0
            and data[1] & 0x06 != 0 and (data[2] >> 4) not in (0x0, 0xF))


#: Every type `sniff_export_type` can answer with, so a route that serves exports can
#: declare them. A page (`text/html`) is not one.
EXPORT_MEDIA_TYPES: tuple[str, ...] = tuple(sorted({
    "image/png", "image/jpeg", "image/gif", "image/webp", "image/svg+xml",
    "audio/mp4", "audio/mpeg", "audio/wav", "video/mp4",
    "application/json", "text/plain", OPAQUE,
    *(media_type for _magic, media_type in _BINARY_SIGNATURES),
    *_TEXT_BY_SUFFIX.values(),
}))


def sniff_export_head(head: bytes) -> str:
    """The type a file's beginning alone settles; empty when the whole file must be read."""
    binary = sniff_media_type(head)
    if binary:
        return binary
    for magic, media_type in _BINARY_SIGNATURES:
        if head.startswith(magic):
            return media_type
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "audio/wav"
    if head[:3] == b"ID3" and head[3:4] in (b"\x02", b"\x03", b"\x04"):
        return "audio/mpeg"  # an ID3v2 tag names its version; "ID3" alone is text
    return ""


def sniff_export_type(data: bytes, path: str) -> str | None:
    """Return None for web pages. Only plain text can take its export type from the path."""
    binary = sniff_export_head(data)
    if binary:
        return binary
    text = _as_text(data)
    if text is None:
        # Not text in any encoding a page is read in, but a page in latin-1
        # or another 8-bit charset still opens like one: refused as a page.
        if _looks_like_html(data[:_HEAD_CHARS].decode("latin-1").lstrip(" \t\n\r\f")):
            return None
        if _is_mpeg_frame(data):
            return "audio/mpeg"  # an MP3 with no ID3 tag
        return OPAQUE
    text = text.removeprefix("﻿")
    head = text.lstrip(" \t\n\r\f")[:_HEAD_CHARS]
    if _looks_like_html(head):
        return None  # a page: the document path's, never an export
    if _looks_like_svg(head):
        return "image/svg+xml"
    if head[:1] in ("{", "["):
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
        if isinstance(parsed, (dict, list)):
            return "application/json"
    name = path.rsplit("/", 1)[-1].lower()
    for suffix, media_type in _TEXT_BY_SUFFIX.items():
        if name.endswith(suffix):
            return media_type
    return "text/plain"


@dataclass(frozen=True, slots=True)
class ComputerExport:
    """A file exported from a room's workspace, tied to its stored bytes, initiating turn,
    session and audit operation.
    """

    id: UUID
    created_at: datetime
    platform: str
    conversation_id: str
    scope: str
    path: str
    destination: str
    sha256: str
    size_bytes: int
    media_type: str
    title: str
    tag_id: str
    operation_id: UUID
    artifact_id: str | None = None
    url: str | None = None
    revised: bool = False
    blob_key: str | None = None
    session_id: UUID | None = None

    def __post_init__(self) -> None:
        if self.destination not in DESTINATIONS:
            raise ValueError(f"unknown export destination {self.destination!r}")
        if not self.media_type or self.media_type in NEVER_EXPORTED:
            raise ValueError(f"media type {self.media_type!r} is not exportable")
        if self.destination == "link" and self.media_type in NOT_AS_LINK:
            raise ValueError(f"{self.media_type} is never published as a link")
        if self.destination == "link" and not (self.artifact_id and self.url):
            raise ValueError("a link export carries its artifact_id and url")
        if self.destination != "link" and (self.artifact_id or self.revised):
            raise ValueError("only a link export carries an artifact_id")
        if not self.blob_key:
            raise ValueError("every export carries its blob key")


def export_ref(export: ComputerExport) -> str:
    """How a reader addresses `export`: a link's `artifact_id`, an attachment's id."""
    if export.destination == "link" and export.artifact_id:
        return export.artifact_id
    return str(export.id)


def download_name(export: ComputerExport) -> str:
    """`safe_file_name` for `export`: its title, with the workspace file's suffix."""
    return safe_file_name(export.title, export.path)


def own_file_name(title: str, path: str) -> str | None:
    """`title` as a file name in its own script, with the suffix of the file at `path` when it
    lacks it: no path and nothing unprintable. None when nothing is left of it."""
    name = "".join(c if c.isprintable() and c not in "/\\" else "_" for c in title).strip()
    base = path.rsplit("/", 1)[-1]
    suffix = _UNSAFE_NAME.sub("_", base.rsplit(".", 1)[-1]) if "." in base.lstrip(".") else ""
    name = name[:_NAME_CHARS]
    if name and suffix and not name.lower().endswith(f".{suffix.lower()}"):
        name += f".{suffix[:_SUFFIX_CHARS]}"
    return name or None


def safe_file_name(title: str, path: str) -> str:
    """A plain ASCII file name: `title` with anything but letters, digits, `.`, `_` and `-`
    replaced, plus the suffix of the file at `path` when the title lacks it. Never empty, never
    a path, never a quote."""
    suffix = ""
    base = path.rsplit("/", 1)[-1]
    if "." in base.lstrip("."):
        suffix = "." + base.rsplit(".", 1)[-1]
    name = _UNSAFE_NAME.sub("_", title).strip("._-")[:_NAME_CHARS] or "file"
    # Capped too: the portal repeats a name of at most 160 characters, and falls
    # back to "file" (losing the suffix) past that.
    safe_suffix = _UNSAFE_NAME.sub("_", suffix)[:_SUFFIX_CHARS]
    if safe_suffix and not name.lower().endswith(safe_suffix.lower()):
        name += safe_suffix
    return name


def normalise_export(export: ComputerExport) -> ComputerExport:
    return replace(export, created_at=ensure_utc_event(export.created_at, field="created_at"))


@dataclass(frozen=True, slots=True)
class SharedPage:
    """One page of the Artifacts list: its rows, newest first, and how many
    rows the whole list has."""

    items: tuple[ComputerExport, ...]
    total: int


@runtime_checkable
class ComputerExportStore(Protocol):
    async def record(self, export: ComputerExport) -> None:
        """Insert-only. MAY raise on a storage failure; the tool counts it and
        still answers, because the export already happened."""
        ...

    async def for_artifact(self, *, artifact_id: str) -> ComputerExport | None:
        """The FIRST export that produced `artifact_id`, or None when no room
        ever exported it through the computer. Its room is the artifact's
        owner: the only room that may revise it. MAY raise."""
        ...

    async def list_shared(
        self, *, rooms: frozenset[RoomKey], limit: int, offset: int, query: str = "",
    ) -> SharedPage:
        """List visible chat exports and the latest revision per link, newest first. Match
        normalized titles literally and case-insensitively. Private files never appear.
        """
        ...

    async def page_shared(
        self,
        *,
        rooms: frozenset[RoomKey],
        limit: int,
        as_of: datetime,
        after: tuple[datetime, UUID] | None = None,
    ) -> tuple[ComputerExport, ...]:
        """At most `limit` entries of the same list as `list_shared`, ordered `created_at desc,
        id asc`, as it stood at `as_of`, strictly past `after`. A file made since never moves
        an entry within a walk. MAY raise."""
        ...

    async def shared_link(
        self, *, artifact_id: str, rooms: frozenset[RoomKey],
    ) -> ComputerExport | None:
        """The newest `link` row of `artifact_id` made in one of `rooms`, or
        None: an artifact in no room of the viewer's is the same None as one
        that does not exist. MAY raise."""
        ...

    async def shared_attachment(
        self, *, export_id: UUID, rooms: frozenset[RoomKey],
    ) -> ComputerExport | None:
        """The `chat` row `export_id` when it was sent in one of `rooms`,
        else None (a `keep` or `link` row by its id is None too). MAY raise."""
        ...
