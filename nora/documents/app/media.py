"""Document picture loading, raster sniffing and opaque blob keys."""

from __future__ import annotations

import re
from dataclasses import dataclass
from uuid import UUID

from nora.domain.api import InvalidCursorError, decode_cursor, encode_cursor
from nora.domain.blobs import CheckedBlob, CheckedBlobs
from nora.domain.documents import DocumentStore, StoredDocument
from nora.domain.ports import BlobStore

_FULL_SHA = re.compile(r"[0-9a-f]{64}")

RASTER_MEDIA_TYPES: tuple[str, ...] = (
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
)


@dataclass(frozen=True, slots=True)
class DocumentPicture:
    """Verified raster picture bytes with their sniffed media type and content hash."""

    media_type: str
    data: bytes
    sha256: str


@dataclass(frozen=True, slots=True)
class OpenedPicture:
    """A checked raster picture with its sniffed media type, to be sent a piece at a time."""

    media_type: str
    blob: CheckedBlob


def is_full_sha(value: str) -> bool:
    """Return True when `value` is a full lowercase hex SHA-256 digest."""
    return isinstance(value, str) and bool(_FULL_SHA.fullmatch(value))


def sniff_raster(data: bytes) -> str | None:
    """Trust signatures alone for PNG, JPEG, GIF and WebP. Return None for anything else because
    mislabeled HTML or SVG can execute scripts."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def encode_blob_key(document_id: UUID, sha256: str) -> str:
    """Encode an opaque versioned blob key naming a document and picture hash."""
    if not is_full_sha(sha256):
        raise ValueError("blob key requires a full lowercase sha256 digest")
    return encode_cursor({"v": 1, "d": str(document_id), "h": sha256})


def decode_blob_key(token: str) -> tuple[UUID, str] | None:
    """Decode an opaque blob key into `(document_id, sha256)`, or None if malformed."""
    try:
        data = decode_cursor(token)
    except InvalidCursorError:
        return None
    if set(data) != {"v", "d", "h"} or type(data["v"]) is not int or data["v"] != 1:
        return None
    raw_id = data["d"]
    raw_sha = data["h"]
    if not isinstance(raw_id, str) or not isinstance(raw_sha, str):
        return None
    try:
        parsed_id = UUID(raw_id)
    except ValueError:
        return None
    if str(parsed_id) != raw_id or not is_full_sha(raw_sha):
        return None
    return parsed_id, raw_sha


async def _names(store: DocumentStore, stored: StoredDocument, sha256: str) -> bool:
    """Whether a revision of `stored`, the current one or an earlier one, names this picture."""
    # Being able to open a document is not a licence to read any picture Nora holds.
    if not is_full_sha(sha256):
        return False
    if sha256 in stored.media:
        return True
    history = await store.history(document_id=stored.summary.id)
    return any(sha256 in entry.media for entry in history)


async def open_document_picture(
    *, store: DocumentStore, blobs: CheckedBlobs, stored: StoredDocument, sha256: str,
) -> OpenedPicture | None:
    """Open one raster picture named by a revision of `stored`, or None if absent. Raises when a
    store fails or the bytes are not the ones named."""
    blob = await blobs.open(key=sha256) if await _names(store, stored, sha256) else None
    media_type = sniff_raster(blob.head) if blob is not None else None
    if blob is None or media_type is None:
        return None
    return OpenedPicture(media_type=media_type, blob=blob)


async def load_document_picture(
    *,
    store: DocumentStore,
    blobs: BlobStore | None,
    stored: StoredDocument,
    sha256: str,
) -> DocumentPicture | None:
    """Load one verified raster picture named by a revision of `stored`, or None if absent.

    Raises when a store fails or the blob store is not wired.
    """
    if not await _names(store, stored, sha256):
        return None
    if blobs is None:
        raise RuntimeError("blob store is not configured")
    data = await blobs.get(key=sha256)
    if not data:
        return None
    media_type = sniff_raster(data)
    if media_type is None:
        return None
    return DocumentPicture(media_type=media_type, data=data, sha256=sha256)
