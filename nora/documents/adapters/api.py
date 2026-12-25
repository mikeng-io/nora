"""Route declaration for the `files` contract on Nora's v1 API."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, TypeVar, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from nora.documents.app.media import RASTER_MEDIA_TYPES, encode_blob_key, is_full_sha
from nora.documents.app.operations import DocumentOperations
from nora.documents.app.reads import (
    DocumentReads,
    NamedRooms,
    PrimaryRoom,
    RevisionView,
    RoomLabel,
    Shown,
)
from nora.domain.api import (
    DEFAULT_PAGE_LIMIT,
    Caller,
    CallerKind,
    ContractName,
    OperationAnswer,
    OperationRequest,
    Page,
    Read,
    ReadRequest,
)
from nora.domain.blobs import CheckedBlobs
from nora.domain.documents import (
    DOCUMENT_QUERY_MAX,
    DocumentOperationKind,
    DocumentOperationOutcome,
    DocumentOperationRecord,
    DocumentRejectionReason,
    DocumentState,
    DocumentStore,
    DocumentSummary,
    ListedState,
    RevisionRecord,
    StoredDocument,
    StoredRevision,
    normalize_query,
)
from nora.domain.managed_ports import BindingStore
from nora.web.v1 import (
    BlobPayload,
    BlobRoute,
    CollectionRoute,
    OperationKindSpec,
    OperationRoute,
    PersonRef,
    RoomRef,
    SubCollectionRoute,
)

T = TypeVar("T")
ItemT = TypeVar("ItemT")

#: What a person's own edit is recorded as; every other writer is Nora.
_PORTAL_WRITER = "portal:"
_MAX_REVISION = 2**31 - 1

_RoomId = Annotated[str, Field(min_length=1, max_length=128, description=(
    "Only this room's, by its id as `GET /v1/management/rooms` gives it."))]


def _now_utc() -> datetime:
    return datetime.now(UTC)


class DocumentListParams(BaseModel):
    """Typed query parameters for `GET /v1/files/documents`."""

    model_config = ConfigDict(extra="forbid")

    state: ListedState = "active"
    room: _RoomId | None = None


class DocumentQueryParams(BaseModel):
    """Typed search filter for `POST /v1/files/queries` (`collection='documents'`)."""

    model_config = ConfigDict(extra="forbid", strict=True)

    words: Annotated[str, Field(min_length=1, max_length=DOCUMENT_QUERY_MAX)]
    state: ListedState = "active"
    room: _RoomId | None = None

    @field_validator("words")
    @classmethod
    def _searchable(cls, value: str) -> str:
        if not normalize_query(value):
            raise ValueError("words must not be blank")
        if "\x00" in value:
            raise ValueError("words hold a character no stored text can hold")
        return value


class DocumentItem(BaseModel):
    """One document summary returned by list and query reads (never a conversation id)."""

    id: str
    title: str
    revision: int
    state: DocumentState
    created_at: datetime
    changed_at: datetime
    #: Who asked for it, only when the viewer may already see them.
    created_by: PersonRef | None = None
    room: RoomRef | None = None
    platform: str


class DocumentBlobRef(BaseModel):
    """Opaque blob key and content hash for one picture a document revision names."""

    key: str
    hash: str


class DocumentDetail(DocumentItem):
    """One document with its checked specification, picture hashes and opaque blob keys."""

    spec: dict[str, Any]
    media: list[str]
    blobs: list[DocumentBlobRef]


class DocumentRevisionItem(BaseModel):
    """One entry of a document's revision history."""

    revision: int
    title: str
    recorded_at: datetime
    author: Literal["person", "nora"]


class DocumentRevisionDetail(DocumentRevisionItem):
    """One revision snapshot with its checked specification, picture hashes and blob keys."""

    spec: dict[str, Any]
    media: list[str]
    blobs: list[DocumentBlobRef]


def _summary_fields(shown: Shown[Any], summary: DocumentSummary) -> dict[str, Any]:
    creator = shown.created_by
    return {
        "id": str(summary.id),
        "title": summary.title,
        "revision": summary.revision,
        "state": summary.state,
        "created_at": summary.created_at,
        "changed_at": summary.updated_at,
        "created_by": PersonRef(id=creator.id, name=creator.name) if creator else None,
        "room": RoomRef(id=shown.room.id, name=shown.room.name) if shown.room else None,
        "platform": summary.platform,
    }


def _to_item(shown: Shown[DocumentSummary]) -> DocumentItem:
    return DocumentItem(**_summary_fields(shown, shown.stored))


def _blob_refs(document_id: UUID, media: tuple[str, ...]) -> list[DocumentBlobRef]:
    return [
        DocumentBlobRef(key=encode_blob_key(document_id, sha), hash=sha)
        for sha in media
        if is_full_sha(sha)
    ]


def _to_detail(shown: Shown[StoredDocument]) -> DocumentDetail:
    return DocumentDetail(
        **_summary_fields(shown, shown.stored.summary),
        spec=shown.stored.spec,
        media=list(shown.stored.media),
        blobs=_blob_refs(shown.stored.summary.id, shown.stored.media),
    )


def _revision_fields(entry: RevisionRecord | StoredRevision) -> dict[str, Any]:
    return {
        "revision": entry.revision,
        "title": entry.title,
        "recorded_at": entry.recorded_at,
        "author": "person" if entry.written_by.startswith(_PORTAL_WRITER) else "nora",
    }


def _to_revision_item(entry: RevisionRecord) -> DocumentRevisionItem:
    return DocumentRevisionItem(**_revision_fields(entry))


def _to_revision_detail(view: RevisionView) -> DocumentRevisionDetail:
    entry = view.stored
    return DocumentRevisionDetail(
        **_revision_fields(entry),
        spec=entry.spec,
        media=list(entry.media),
        blobs=_blob_refs(view.document_id, entry.media),
    )


def _map_item_read(read: Read[T], project: Callable[[T], ItemT]) -> Read[ItemT]:
    payload = project(read.payload) if read.payload is not None else None
    mapped: Read[ItemT] = replace(cast("Any", read), payload=payload)
    return mapped


def _map_page_read(read: Read[Page[T]], project: Callable[[T], ItemT]) -> Read[Page[ItemT]]:
    def _page(page: Page[T]) -> Page[ItemT]:
        items = tuple(project(entry) for entry in page.items)
        mapped: Page[ItemT] = replace(cast("Any", page), items=items)
        return mapped

    return _map_item_read(read, _page)


def _viewer_id(request: ReadRequest) -> str:
    person_id = request.caller.person_id
    if person_id is None:
        raise ValueError("documents route requires a person caller")
    return person_id


def documents_route(
    *,
    store: DocumentStore,
    bindings: BindingStore,
    named_rooms: NamedRooms,
    room_label: RoomLabel | None = None,
    primary_room: PrimaryRoom | None = None,
    clock: Callable[[], datetime] = _now_utc,
) -> CollectionRoute[DocumentItem]:
    """Declare the `files` contract's `documents` collection, its query endpoint and `revisions`."""
    reads = DocumentReads(
        store=store,
        bindings=bindings,
        named_rooms=named_rooms,
        room_label=room_label, primary_room=primary_room,
        clock=clock,
    )

    async def _list_documents(request: ReadRequest) -> Read[Page[DocumentItem]]:
        params: DocumentListParams = (
            request.params if isinstance(request.params, DocumentListParams)
            else DocumentListParams()
        )
        result = await reads.list_documents(
            _viewer_id(request),
            state=params.state,
            room=params.room,
            cursor=request.cursor,
            limit=request.limit if request.limit is not None else DEFAULT_PAGE_LIMIT,
        )
        return _map_page_read(result, _to_item)

    async def _query_documents(request: ReadRequest) -> Read[Page[DocumentItem]]:
        if not isinstance(request.params, DocumentQueryParams):
            raise TypeError("query_documents requires DocumentQueryParams")
        result = await reads.list_documents(
            _viewer_id(request),
            state=request.params.state,
            query=request.params.words,
            room=request.params.room,
            cursor=request.cursor,
            limit=request.limit if request.limit is not None else DEFAULT_PAGE_LIMIT,
        )
        return _map_page_read(result, _to_item)

    async def _get_document(request: ReadRequest) -> Read[DocumentDetail]:
        if request.item_id is None:
            raise ValueError("get_document requires item_id")
        result = await reads.get_document(_viewer_id(request), ref=request.item_id)
        return _map_item_read(result, _to_detail)

    async def _list_revisions(request: ReadRequest) -> Read[Page[DocumentRevisionItem]]:
        if request.item_id is None:
            raise ValueError("list_revisions requires item_id")
        result = await reads.list_revisions(
            _viewer_id(request), ref=request.item_id, cursor=request.cursor,
            limit=request.limit if request.limit is not None else DEFAULT_PAGE_LIMIT,
        )
        return _map_page_read(result, _to_revision_item)

    async def _get_revision(request: ReadRequest) -> Read[DocumentRevisionDetail]:
        if request.item_id is None or request.sub_item_id is None:
            raise ValueError("get_revision requires item_id and sub_item_id")
        result = await reads.get_revision(
            _viewer_id(request),
            ref=request.item_id,
            revision_ref=request.sub_item_id,
        )
        return _map_item_read(result, _to_revision_detail)

    revisions = SubCollectionRoute(
        name="revisions",
        stable_name="document_revisions",
        item_type=DocumentRevisionItem,
        detail_type=DocumentRevisionDetail,
        list_handler=_list_revisions,
        item_handler=_get_revision,
        paged=True,
        item_param="n",
    )

    return CollectionRoute(
        contract=ContractName.FILES,
        collection="documents",
        stable_name="documents",
        summary="List the documents of the rooms the caller may view.",
        item_type=DocumentItem,
        detail_type=DocumentDetail,
        callers=frozenset({CallerKind.PERSON}),
        list_handler=_list_documents,
        item_handler=_get_document,
        query_type=DocumentListParams,
        paged=True,
        query_body_type=DocumentQueryParams,
        query_handler=_query_documents,
        sub_collection=revisions,
    )


class ArchiveDocumentOperation(BaseModel):
    """Typed request body for the `archive` document operation."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    kind: Literal["archive"]
    subject: UUID
    observed_revision: Annotated[int, Field(ge=1, le=_MAX_REVISION)]


class DeleteDocumentOperation(BaseModel):
    """Typed request body for the `delete` document operation."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    kind: Literal["delete"]
    subject: UUID
    observed_revision: Annotated[int, Field(ge=1, le=_MAX_REVISION)]


class RestoreDocumentOperation(BaseModel):
    """Typed request body for `restore`: without `revision` activates archived; with `revision`
    publishes that earlier revision again."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    kind: Literal["restore"]
    subject: UUID
    observed_revision: Annotated[int, Field(ge=1, le=_MAX_REVISION)]
    revision: Annotated[int, Field(ge=1, le=_MAX_REVISION)] | None = None


class PublishDocumentOperation(BaseModel):
    """Declared request body for `publish`; answers `unsupported` until content writes land."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    kind: Literal["publish"]
    subject: UUID
    observed_revision: Annotated[int, Field(ge=1, le=_MAX_REVISION)]


class ReviseDocumentOperation(BaseModel):
    """Declared request body for `revise`; answers `unsupported` until content writes land."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    kind: Literal["revise"]
    subject: UUID
    observed_revision: Annotated[int, Field(ge=1, le=_MAX_REVISION)]


class DocumentOperationItem(BaseModel):
    """One recorded document operation: echoed ids, outcome, revision and state only."""

    id: str
    kind: DocumentOperationKind
    subject: str
    outcome: DocumentOperationOutcome
    reason: DocumentRejectionReason | None = None
    revision: int | None = None
    state: DocumentState | None = None
    recorded_at: datetime


def _to_operation_item(record: DocumentOperationRecord) -> DocumentOperationItem:
    return DocumentOperationItem(
        id=str(record.id),
        kind=record.kind,
        subject=str(record.subject),
        outcome=record.outcome,
        reason=record.reason,
        revision=record.revision,
        state=record.state,
        recorded_at=record.recorded_at,
    )


def _map_operation_answer(
    answer: OperationAnswer[DocumentOperationRecord],
) -> OperationAnswer[DocumentOperationItem]:
    payload = _to_operation_item(answer.payload) if answer.payload is not None else None
    mapped: OperationAnswer[DocumentOperationItem] = replace(cast("Any", answer), payload=payload)
    return mapped


def _actor_id(request: OperationRequest) -> str:
    person_id = request.caller.person_id
    if person_id is None:
        raise ValueError("documents operation route requires a person caller")
    return person_id


def documents_operations_route(
    *,
    store: DocumentStore,
    named_rooms: NamedRooms,
    clock: Callable[[], datetime] = _now_utc,
) -> OperationRoute:
    """Declare `POST /v1/files/operations` and `GET /v1/files/operations/{id}`."""
    ops = DocumentOperations(store=store, named_rooms=named_rooms, clock=clock)

    async def _submit(request: OperationRequest) -> OperationAnswer[DocumentOperationItem]:
        body = request.payload
        if not isinstance(
            body,
            (
                ArchiveDocumentOperation,
                DeleteDocumentOperation,
                RestoreDocumentOperation,
                PublishDocumentOperation,
                ReviseDocumentOperation,
            ),
        ):
            raise TypeError("unexpected documents operation payload")
        target_rev = body.revision if isinstance(body, RestoreDocumentOperation) else None
        result = await ops.apply(
            actor=_actor_id(request),
            operation_id=body.id,
            kind=body.kind,
            subject=body.subject,
            observed_revision=body.observed_revision,
            revision=target_rev,
        )
        return _map_operation_answer(result)

    async def _get(request: ReadRequest) -> Read[DocumentOperationItem]:
        if request.item_id is None:
            raise ValueError("get_operation requires item_id")
        result = await ops.get_operation(_viewer_id(request), operation_id=request.item_id)
        return _map_item_read(result, _to_operation_item)

    return OperationRoute(
        contract=ContractName.FILES,
        stable_name="document_operations",
        callers=frozenset({CallerKind.PERSON}),
        kinds=(
            OperationKindSpec("archive", ArchiveDocumentOperation),
            OperationKindSpec("delete", DeleteDocumentOperation),
            OperationKindSpec("restore", RestoreDocumentOperation),
            OperationKindSpec("publish", PublishDocumentOperation),
            OperationKindSpec("revise", ReviseDocumentOperation),
        ),
        result_type=DocumentOperationItem,
        submit_handler=_submit,
        get_handler=_get,
    )


def documents_blob_route(
    *,
    store: DocumentStore,
    bindings: BindingStore,
    named_rooms: NamedRooms,
    blobs: CheckedBlobs | None = None,
    clock: Callable[[], datetime] = _now_utc,
) -> BlobRoute:
    """Declare the `files` picture blob read route (`GET /v1/files/blobs/{key}`)."""
    reads = DocumentReads(
        store=store,
        bindings=bindings,
        named_rooms=named_rooms,
        blobs=blobs,
        clock=clock,
    )

    async def _get_blob(caller: Caller, key: str) -> Read[BlobPayload]:
        person_id = caller.person_id
        if person_id is None:
            raise ValueError("documents blob route requires a person caller")
        result = await reads.get_blob(person_id, key)
        return _map_item_read(
            result,
            lambda pic: BlobPayload(media_type=pic.media_type, content=pic.blob),
        )

    return BlobRoute(
        contract=ContractName.FILES,
        stable_name="document_blobs",
        callers=frozenset({CallerKind.PERSON}),
        media_types=RASTER_MEDIA_TYPES,
        handler=_get_blob,
    )
