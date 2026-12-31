"""Room documents are append-only revisions. Read the highest revision directly to avoid stale
heads and expose competing writes as conflicts. A document a person may not read answers
exactly like an unknown id, never a distinct "forbidden", so an id never confirms existence.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol, get_args, runtime_checkable
from uuid import UUID

from nora.domain.api import ContractName
from nora.domain.changes import Change
from nora.domain.clearance import Clearance
from nora.domain.lineage import ROW, Lineage, room_key, unresolved

#: A room as the policy keys it: `(platform, conversation_id)`.
RoomKey = tuple[str, str]

#: The collections a new document or a new revision touches.
WRITTEN_COLLECTIONS = ("documents", "revisions")


def document_change(room: RoomKey, collections: tuple[str, ...]) -> Change:
    """The change a document write in `room` publishes; the room is the contract's scope."""
    return Change(ContractName.FILES, collections, room)


def state_change_collections(before: str, after: str) -> tuple[str, ...]:
    """What a change of state touches: nothing when it stays, revisions too when it hides them."""
    if before == after:
        return ()
    return WRITTEN_COLLECTIONS if "deleted" in (before, after) else ("documents",)

#: Keep lifecycle states aligned with the database constraint.
DocumentState = Literal["active", "archived", "deleted"]
DOCUMENT_STATES: tuple[str, ...] = get_args(DocumentState)
#: What a person's list can be filtered to. `deleted` is never listed.
ListedState = Literal["active", "archived"]

#: Closed set of operation kinds for the `files` contract.
DocumentOperationKind = Literal["publish", "revise", "restore", "archive", "delete"]
DOCUMENT_OPERATION_KINDS: tuple[str, ...] = get_args(DocumentOperationKind)

#: Outcomes persisted in `document_operation` (only complete and rejected are recorded).
DocumentOperationOutcome = Literal["complete", "rejected"]
DOCUMENT_OPERATION_OUTCOMES: tuple[str, ...] = get_args(DocumentOperationOutcome)

#: Closed set of rejection reasons for document operations.
DocumentRejectionReason = Literal[
    "no_such_document",
    "stale_revision",
    "not_active",
    "already_current",
    "no_such_revision",
    "invalid_document",
    "operation_conflict",
]
DOCUMENT_REJECTION_REASONS: tuple[str, ...] = get_args(DocumentRejectionReason)

#: Rejection reasons persisted in `document_operation` (operation_conflict never overwrites).
STORED_REJECTION_REASONS: tuple[str, ...] = tuple(
    r for r in DOCUMENT_REJECTION_REASONS if r != "operation_conflict"
)

#: Use a short hex prefix because UUIDs cannot pass egress. Resolve only among documents visible
#: to the viewer.
DOCUMENT_HANDLE_CHARS = 12
_HANDLE = re.compile(r"[0-9a-f]{12}")


#: The longest search text a listing accepts. A caller refuses a longer one; the store
#: never sees it, so a query is a few words and never a way to make it scan on a huge needle.
DOCUMENT_QUERY_MAX = 200


def normalize_query(text: str) -> str:
    """A search text as the store matches it: trimmed, inner whitespace collapsed to one
    space. Empty means "no search". Callers check `DOCUMENT_QUERY_MAX` first."""
    return " ".join(text.split())


def handle_of(document_id: UUID) -> str:
    """The short handle of `document_id`."""
    return document_id.hex[:DOCUMENT_HANDLE_CHARS]


def is_handle(text: str) -> bool:
    """Whether `text` is exactly a document handle (lowercase hex, 12 characters). The one
    check a handle passes before it may reach a query."""
    return _HANDLE.fullmatch(text) is not None


@dataclass(frozen=True)
class DocumentAuthority:
    """An autonomous session's explicit agenda-room capability, never a person.

    Who may know what of these rooms is asked of Clearance on every operation.
    Evidence is the actual rows handed to this session, keyed by id.
    """

    unit: str
    rooms: frozenset[RoomKey]
    session_id: int
    evidence: tuple[tuple[int, str, str, str], ...] = ()
    as_of_ms: int | None = None
    read_only: bool = False
    #: Nora thinks and shows it to nobody: over the whole unit, or over the private `chat`.
    #: Otherwise it is read for whoever is in the room.
    alone: bool = False
    chat: RoomKey | None = None


class DocumentsUnreadError(RuntimeError):
    """What is closed might be open: a list of people it rests on could not be read."""


def open_to(
    held: Clearance | None, might: Clearance | None, every: Iterable[Any], *, origin: str,
) -> bool | None:
    """Whether all of `every` sources are open to who holds `held`; None where they would be only
    under `might`, which is `held` had every list been read. What is closed under both is closed."""
    every, source = tuple(every), "document_revision"
    if held is not None and all(
            held.permits(sources, origin=origin, source=source) for sources in every):
        return True
    if might is not None and all(
            might.permits(sources, origin=origin, source=source)
            or might.unsure(sources, origin=origin, source=source) for sources in every):
        return None
    return False


@dataclass(frozen=True, slots=True)
class DocumentReader:
    """Who a document is read for, asked anew for each answer: the rooms whose documents are
    theirs to read, each with what Clearance lets them know there."""

    places: Mapping[RoomKey, Clearance] = field(default_factory=dict)
    #: Those of `places` that name nobody: only what the reader asked for themself is theirs there.
    kept: frozenset[RoomKey] = frozenset()
    #: Every id of the one reader, for what they asked for.
    makers: frozenset[str] = frozenset()
    #: `places` had every list of people been read; a room that is not here is as in `places`.
    might: Mapping[RoomKey, Clearance] = field(default_factory=dict)

    @property
    def rooms(self) -> frozenset[RoomKey]:
        """The rooms that name the reader."""
        return frozenset(self.places) - self.kept

    @property
    def reach(self) -> dict[RoomKey, Clearance]:
        """Where a document may be theirs to read, or may only for a list that was not read."""
        return {**self.places, **self.might}

    @property
    def unread(self) -> bool:
        """Whether a room may be missing only because its people could not be read."""
        return any(room not in self.places or not held.rooms <= self.places[room].rooms
                   for room, held in self.might.items())

    def opens_no_more_than(self, earlier: DocumentReader) -> bool:
        """Whether nothing was opened since `earlier`, so what that found is still all there is."""
        return self.kept <= earlier.kept and all(
            room in earlier.places and held.rooms <= earlier.places[room].rooms
            for room, held in self.places.items())

    def may_read(self, summary: DocumentSummary) -> bool:
        """Whether every revision is open to the reader: one they may not read closes them all.
        Raises where it is closed only because nobody could look."""
        room = (summary.platform, summary.conversation_id)
        if room in self.kept and summary.created_by not in self.makers:
            return False
        held = self.places.get(room)
        found = open_to(held, self.might.get(room, held), summary.sources, origin=room_key(*room))
        if found is None:
            raise DocumentsUnreadError
        return found


class DocumentReaders(Protocol):
    """Every read of documents asks one of these first."""

    async def oneself(self, person_id: str, *, outside: bool = False) -> DocumentReader:
        """For one person on their own pages, over every unit; `outside`, for an MCP client of
        theirs: no document of a private chat, or made from what may not leave Nora."""
        ...

    async def in_room(
        self, platform: str, conversation_id: str, asker: str | DocumentAuthority | None,
    ) -> DocumentReader:
        """For everybody in a room, where `asker` asks for it."""
        ...

    async def cleared(
        self, platform: str, conversation_id: str, asker: str | DocumentAuthority,
        summary: DocumentSummary | None, sources: Any,
    ) -> bool:
        """Whether everybody who may read a document of the room now, or a new one there, may know
        `sources`. Raises `DocumentsUnreadError` when that cannot be told."""
        ...


def joined_sources(room: RoomKey, *parts: Any) -> list[Any]:
    """The sources of a revision made from all of `parts`, each as a record stores its own. What
    says nothing of where it is from stays in the room."""
    origin = room_key(*room)
    entries = [entry for part in parts for entry in (
        [e for _, held in Lineage.from_json(part, origin=origin).sections for e in held]
        or [unresolved(origin)])]
    return [entry.to_json() for entry in Lineage.of({ROW: entries}).section(ROW)]


def without_map_coordinates(spec: dict[str, Any]) -> dict[str, Any]:
    """`spec` with every Map's `lat`, `lng` and `route` removed."""
    out = copy.deepcopy(spec)
    stack = [out.get("root")]
    while stack:
        node = stack.pop()
        if not isinstance(node, dict):
            continue
        if node.get("type") == "Map":
            props = node.get("props") or {}
            props.pop("route", None)
            for place in props.get("places") or []:
                if isinstance(place, dict):
                    place.pop("lat", None)
                    place.pop("lng", None)
        stack.extend(node.get("children") or [])
    return out


class NaiveDocumentDatetimeError(ValueError):
    """A datetime reached the document store without a timezone."""


class DocumentExistsError(Exception):
    """`create` was given an id that is already a document."""


class DocumentCommitUncertainError(Exception):
    """A document write's commit answer was lost; whether it committed is unknown."""


def ensure_utc_document(value: datetime, *, field: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise NaiveDocumentDatetimeError(f"{field} must be timezone-aware; got naive {value!r}.")
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class RevisionIn:
    """One revision as the publish service hands it over: already checked. `spec` is
    the checker's normalised document, `sha256` the hash of its canonical form,
    `text` the search text, `media` the full sha256 of every picture it names."""

    title: str
    spec: dict[str, Any]
    text: str
    sha256: str
    media: tuple[str, ...]
    written_by: str
    #: What it was made from, as every record of Nora's stores it (`nora.domain.lineage`); None is
    #: not known, which keeps it with the people of its room.
    sources: Any = None


@dataclass(frozen=True, slots=True)
class DocumentSummary:
    """What a list shows. `created_at` is when the document first existed;
    `updated_at` is when its current revision was written."""

    id: UUID
    platform: str
    conversation_id: str
    created_by: str
    title: str
    revision: int
    created_at: datetime
    updated_at: datetime
    state: DocumentState = "active"
    #: Who wrote the LATEST state row ("" when there is none: the document was never put away).
    state_by: str = ""
    #: The sources of every revision, oldest first.
    sources: tuple[Any, ...] = (None,)


@dataclass(frozen=True, slots=True)
class StoredDocument:
    """A document at its current revision."""

    summary: DocumentSummary
    spec: dict[str, Any]
    text: str
    sha256: str
    media: tuple[str, ...]
    written_by: str


@dataclass(frozen=True, slots=True)
class RevisionRecord:
    """One entry of a document's history. `media` is every picture that revision names,
    so the picture route can serve a picture an EARLIER revision shows (the portal's
    history view)."""

    revision: int
    title: str
    sha256: str
    written_by: str
    recorded_at: datetime
    media: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class StoredRevision:
    """One revision's full snapshot, as it was written: never the current one unless it
    IS the current one. What the portal's history view shows and what a restore copies."""

    revision: int
    title: str
    spec: dict[str, Any]
    text: str
    sha256: str
    media: tuple[str, ...]
    written_by: str
    recorded_at: datetime
    sources: Any = None


@dataclass(frozen=True, slots=True)
class DocumentOperationIn:
    """One operation record to persist atomically with its effect (or alone for a rejection)."""

    actor: str
    id: UUID
    kind: DocumentOperationKind
    subject: UUID
    digest: str
    outcome: DocumentOperationOutcome
    reason: DocumentRejectionReason | None = None
    revision: int | None = None
    state: DocumentState | None = None


@dataclass(frozen=True, slots=True)
class DocumentOperationRecord:
    """One persisted document operation record (ids and numbers only, never document content)."""

    actor: str
    id: UUID
    kind: DocumentOperationKind
    subject: UUID
    digest: str
    outcome: DocumentOperationOutcome
    reason: DocumentRejectionReason | None
    revision: int | None
    state: DocumentState | None
    recorded_at: datetime


@dataclass(frozen=True, slots=True)
class OperationWriteOutcome:
    """Result of recording an operation alone (`record_operation`): `ok` carries the stored record
    (newly inserted or identical repeat); `conflict` means the same id has another digest."""

    status: Literal["ok", "conflict"]
    record: DocumentOperationRecord | None = None


@dataclass(frozen=True, slots=True)
class StateChangeOutcome:
    """Result of `change_state`: `ok` carries the document (and recorded operation when given);
    `stale_revision` carries `current_revision`; `duplicate` carries the prior operation record."""

    status: Literal[
        "ok", "not_found", "stale_revision", "duplicate", "operation_conflict"
    ]
    document: StoredDocument | None = None
    current_revision: int | None = None
    operation: DocumentOperationRecord | None = None


@dataclass(frozen=True, slots=True)
class RevisionOutcome:
    """A successful write returns the new head. Reread on conflict and restore inactive
    documents before retrying. A missing id cannot be revised.
    """

    status: Literal[
        "ok", "conflict", "not_found", "not_active", "duplicate", "operation_conflict"
    ]
    document: StoredDocument | None = None
    current_revision: int | None = None
    operation: DocumentOperationRecord | None = None


@dataclass(frozen=True, slots=True)
class DocumentCursor:
    """One place in a walk of `(updated_at desc, id asc)` as the documents stood at `as_of`, the
    walk's start: a revision made since never moves a document within the walk."""

    as_of: datetime
    updated_at: datetime
    document_id: UUID

    def __post_init__(self) -> None:
        for name in ("as_of", "updated_at"):
            object.__setattr__(self, name, ensure_utc_document(getattr(self, name), field=name))


@dataclass(frozen=True, slots=True)
class VisibleSlice:
    """One keyset-paged slice of visible documents, with no total count."""

    items: tuple[DocumentSummary, ...]
    has_more: bool
    next: DocumentCursor | None = None


@dataclass(frozen=True, slots=True)
class RevisionSlice:
    """One slice of a document's revisions, newest first, with no total count."""

    items: tuple[RevisionRecord, ...]
    has_more: bool


@runtime_checkable
class DocumentStore(Protocol):
    """A read for a `DocumentReader` raises `DocumentsUnreadError` where nobody could tell whether
    something is open to them."""

    async def create(
        self,
        *,
        document_id: UUID,
        platform: str,
        conversation_id: str,
        created_by: str,
        revision: RevisionIn,
    ) -> StoredDocument:
        """Write revision 1. Raises `DocumentExistsError` for a taken id."""
        ...

    async def add_revision(
        self,
        *,
        document_id: UUID,
        base_revision: int,
        revision: RevisionIn,
        operation: DocumentOperationIn | None = None,
    ) -> RevisionOutcome:
        """Write revision `base_revision + 1`, only while the document is `active`."""
        ...

    async def change_state(
        self,
        *,
        document_id: UUID,
        state: DocumentState,
        set_by: str,
        observed_revision: int | None = None,
        allow_from_deleted: bool = False,
        skip_if_unchanged: bool = False,
        operation: DocumentOperationIn | None = None,
    ) -> StateChangeOutcome:
        """Change lifecycle state under the document lock, checking deletion, observed revision
        and optional operation idempotency atomically."""
        ...

    async def set_state(
        self,
        *,
        document_id: UUID,
        state: DocumentState,
        set_by: str,
    ) -> bool:
        """Append a `document_state` row. `False` (and nothing written) when there is no
        such document. Who may do this is the caller's check, made before the call."""
        ...

    async def operation(
        self, *, actor: str, operation_id: UUID,
    ) -> DocumentOperationRecord | None:
        """Read back one actor's recorded document operation by id, or `None` if absent."""
        ...

    async def record_operation(
        self, record: DocumentOperationIn,
    ) -> OperationWriteOutcome:
        """Insert a document operation record that applied nothing; same digest returns the
        existing record (`ok`), different digest returns `conflict`."""
        ...

    async def get(self, *, document_id: UUID) -> StoredDocument | None:
        """The current document in ANY state, with no visibility check: for the service
        that publishes into a room, never for a reader."""
        ...

    async def history(self, *, document_id: UUID) -> tuple[RevisionRecord, ...]:
        """Every revision, oldest first."""
        ...

    async def page_history(
        self, *, document_id: UUID, before: int | None, limit: int,
    ) -> RevisionSlice:
        """At most `limit` revisions numbered below `before`, newest first."""
        ...

    async def revision(self, *, document_id: UUID, revision: int) -> StoredRevision | None:
        """Revision `revision` of a document in ANY state, or `None` when there is no such
        revision. NO visibility check: the caller gates on `get_visible` first."""
        ...

    async def page_visible(
        self,
        *,
        reader: DocumentReader,
        limit: int,
        after: DocumentCursor | None = None,
        state: ListedState = "active",
        query: str = "",
        within: frozenset[RoomKey] | None = None,
    ) -> VisibleSlice:
        """Page the documents `reader` may read by place in `(updated_at desc, id asc)` as they
        stood when the walk began, without counting the total set; `next` continues the same walk.
        `within` keeps those of some rooms, the person's own included."""
        ...

    async def list_room(
        self,
        *,
        platform: str,
        conversation_ids: frozenset[str],
        limit: int,
        reader: DocumentReader,
        states: tuple[DocumentState, ...] = ("active",),
        as_of_ms: int | None = None,
    ) -> tuple[DocumentSummary, ...]:
        """Filter by room, state and reader before limiting because inaccessible recent rows can
        crowd older visible documents out of the result. `as_of_ms` shows each as it then was.
        """
        ...

    async def get_visible(
        self, *, document_id: UUID, reader: DocumentReader
    ) -> StoredDocument | None:
        """The current document if `reader` may read it and it is not deleted, else
        `None`. An archived document is returned: it still opens by its link."""
        ...

    async def visible_among(
        self, *, document_ids: frozenset[UUID], reader: DocumentReader,
    ) -> tuple[DocumentSummary, ...]:
        """Those of `document_ids` that `get_visible` would give `reader`, in one read."""
        ...

    async def find_by_handle(self, *, handle: str, limit: int = 10) -> tuple[StoredDocument, ...]:
        """Search all states without visibility filtering for publisher collision checks and
        room resolution only. Invalid handles yield no matches.
        """
        ...

    async def get_visible_by_handle(
        self, *, handle: str, reader: DocumentReader
    ) -> StoredDocument | None:
        """Filter by visibility before matching so a prefix cannot expose private documents.
        Return None for invalid, missing and ambiguous handles alike.
        """
        ...

    async def aclose(self) -> None: ...
