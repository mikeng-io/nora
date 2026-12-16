"""Inject current rooms to keep policy loading out of web handlers. Check authorship or membership
on every read for immediate revocation. Apply state, search and visibility together in SQL.
Hidden and deleted documents look missing. State changes use the read gate, so only Nora in-room
or the database can restore deleted documents. The portal validates stored specs before drawing."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Literal, cast
from uuid import UUID

from nora.domain.documents import (
    DOCUMENT_STATES,
    DocumentState,
    DocumentStore,
    DocumentSummary,
    ListedState,
    RoomKey,
    StoredDocument,
    is_handle,
    normalize_query,
)
from nora.domain.ports import BlobStore
from nora.persons import Persons

#: (platform, conversation_id) -> the operator's label of that room, "" when none.
RoomLabel = Callable[[str, str], str]

MAX_PAGE_SIZE = 50
# A page number past this is a mistake or an attack, never a place to be: the SQL store's
# OFFSET is a 32-bit-safe integer (a 30-digit `page` would be a 500).
MAX_PAGE = 100_000


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _creator(persons: Persons, person_id: str) -> dict[str, str]:
    ref = persons.by_person.get(person_id)
    return {"personId": person_id, "name": ref.name if ref is not None else person_id}


def _room_label(
    rooms: frozenset[RoomKey], label_of: RoomLabel | None, s: DocumentSummary
) -> str:
    """Hide room labels from former members even if authorship still grants document access."""
    if label_of is None or (s.platform, s.conversation_id) not in rooms:
        return ""
    return label_of(s.platform, s.conversation_id)


def _summary(persons: Persons, s: DocumentSummary, room_label: str = "") -> dict[str, object]:
    # The room's id is not shown: a viewer needs to know a document is from a room they
    # are in, not which chat id it is. The platform and the room's label are enough.
    return {
        "id": str(s.id),
        "title": s.title,
        "revision": s.revision,
        "platform": s.platform,
        "roomLabel": room_label,
        "createdAt": _iso(s.created_at),
        "updatedAt": _iso(s.updated_at),
        "createdBy": _creator(persons, s.created_by),
        "state": s.state,
    }


async def build_documents_payload(
    *,
    store: DocumentStore,
    rooms_of: Callable[[str], frozenset[RoomKey]],
    persons: Persons,
    person_id: str,
    page: int,
    page_size: int,
    state: ListedState = "active",
    query: str = "",
    room_label: RoomLabel | None = None,
) -> dict[str, object]:
    page = min(max(1, page), MAX_PAGE)
    page_size = min(max(1, page_size), MAX_PAGE_SIZE)
    rooms = rooms_of(person_id)
    needle = normalize_query(query)
    result = await store.list_visible(
        person_id=person_id,
        rooms=rooms,
        limit=page_size,
        offset=(page - 1) * page_size,
        state=state,
        query=needle,
    )
    return {
        "documents": [
            _summary(persons, s, _room_label(rooms, room_label, s)) for s in result.items
        ],
        "page": page,
        "pageSize": page_size,
        "total": result.total,
        "state": state,
        "query": needle,
    }


@dataclass(frozen=True)
class StateChange:
    """The portal's state write. `ok` carries the document's new summary; `not_found` is
    every reason the viewer must not tell apart (no such document, not theirs, deleted);
    `bad_state` is a state that is not one of `DOCUMENT_STATES`."""

    status: Literal["ok", "not_found", "bad_state"]
    body: dict[str, object] | None = None


async def change_document_state(
    *,
    store: DocumentStore,
    rooms_of: Callable[[str], frozenset[RoomKey]],
    persons: Persons,
    person_id: str,
    document_id: UUID,
    state: str,
    room_label: RoomLabel | None = None,
) -> StateChange:
    if state not in DOCUMENT_STATES:
        return StateChange("bad_state")
    # The read gate IS the write gate: whoever may open it (its creator, or a person a
    # room it was made in names) may archive, delete or restore it. A deleted document
    # is not visible, so it cannot be restored from here.
    rooms = rooms_of(person_id)
    stored = await store.get_visible(document_id=document_id, person_id=person_id, rooms=rooms)
    if stored is None:
        return StateChange("not_found")
    wanted = cast(DocumentState, state)
    if stored.summary.state != wanted and not await store.set_state(
        document_id=document_id, state=wanted, set_by=person_id
    ):
        return StateChange("not_found")
    summary = replace(stored.summary, state=wanted)
    return StateChange("ok", _summary(persons, summary, _room_label(rooms, room_label, summary)))


async def build_document_payload(
    *,
    store: DocumentStore,
    rooms_of: Callable[[str], frozenset[RoomKey]],
    persons: Persons,
    person_id: str,
    document_id: UUID,
    room_label: RoomLabel | None = None,
) -> dict[str, object] | None:
    rooms = rooms_of(person_id)
    stored = await store.get_visible(document_id=document_id, person_id=person_id, rooms=rooms)
    return _detail(persons, stored, _label_of(rooms, room_label, stored))


async def build_document_payload_by_handle(
    *,
    store: DocumentStore,
    rooms_of: Callable[[str], frozenset[RoomKey]],
    persons: Persons,
    person_id: str,
    handle: str,
    room_label: RoomLabel | None = None,
) -> dict[str, object] | None:
    """Match 12-hex prefixes among visible documents only. Return None for malformed, missing,
    hidden or ambiguous references so a handle cannot reveal a document."""
    if not is_handle(handle):
        return None
    rooms = rooms_of(person_id)
    stored = await store.get_visible_by_handle(handle=handle, person_id=person_id, rooms=rooms)
    return _detail(persons, stored, _label_of(rooms, room_label, stored))


def _label_of(
    rooms: frozenset[RoomKey], label_of: RoomLabel | None, stored: StoredDocument | None
) -> str:
    return "" if stored is None else _room_label(rooms, label_of, stored.summary)


def _detail(
    persons: Persons, stored: StoredDocument | None, room_label: str = ""
) -> dict[str, object] | None:
    if stored is None:
        return None
    return {
        **_summary(persons, stored.summary, room_label),
        "document": stored.spec,
        "media": list(stored.media),
    }


_FULL_SHA = re.compile(r"[0-9a-f]{64}")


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


@dataclass(frozen=True)
class DocumentMedia:
    """Return the same not_found for hidden or missing documents, unreferenced pictures, absent
    bytes and non-raster files. Reserve unavailable for failed checks."""

    status: Literal["ok", "not_found", "unavailable"]
    media_type: str = ""
    data: bytes = b""


def _not_found() -> DocumentMedia:
    return DocumentMedia("not_found")


async def build_document_media(
    *,
    store: DocumentStore,
    rooms_of: Callable[[str], frozenset[RoomKey]],
    blobs: BlobStore | None,
    person_id: str,
    document_id: UUID,
    sha: str,
) -> DocumentMedia:
    # The address is a full sha256 in lower case: it is compared with what the document
    # names, so a prefix or a different case must not match by accident.
    if not _FULL_SHA.fullmatch(sha):
        return _not_found()
    try:
        stored = await store.get_visible(
            document_id=document_id, person_id=person_id, rooms=rooms_of(person_id),
        )
    except Exception:  # noqa: BLE001 - a store that is down is "could not check"
        return DocumentMedia("unavailable")
    # Readable, AND named by one of ITS revisions (the current one, or an earlier one the
    # history view shows): being able to open a document is not a
    # licence to read any picture Nora holds.
    if stored is None:
        return _not_found()
    if sha not in stored.media:
        try:
            history = await store.history(document_id=document_id)
        except Exception:  # noqa: BLE001
            return DocumentMedia("unavailable")
        if not any(sha in h.media for h in history):
            return _not_found()
    if blobs is None:
        return DocumentMedia("unavailable")
    try:
        data = await blobs.get(key=sha)
    except Exception:  # noqa: BLE001
        return DocumentMedia("unavailable")
    if not data:
        return _not_found()
    media_type = sniff_raster(data)
    if media_type is None:
        return _not_found()
    return DocumentMedia("ok", media_type, data)
