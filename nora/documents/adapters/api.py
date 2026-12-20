"""Route declaration for the `documents` contract on Nora's v1 API."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from nora.documents.app.reads import (
    DocumentDetailView,
    DocumentReads,
    DocumentSummaryView,
    NamedRooms,
    RevisionDetailView,
    RevisionSummaryView,
    RevisionWriterKind,
    RoomLabel,
)
from nora.domain.api import (
    DEFAULT_PAGE_LIMIT,
    CallerKind,
    ContractName,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
)
from nora.domain.documents import (
    DOCUMENT_QUERY_MAX,
    DocumentState,
    DocumentStore,
    ListedState,
    normalize_query,
)
from nora.domain.managed_ports import BindingStore
from nora.web.v1 import CollectionRoute, SubCollectionRoute


def _now_utc() -> datetime:
    return datetime.now(UTC)


class DocumentListParams(BaseModel):
    """Typed query parameters for `GET /v1/documents/documents`."""

    model_config = ConfigDict(extra="forbid")

    state: ListedState = "active"


class DocumentQueryParams(BaseModel):
    """Typed search filter for `POST /v1/documents/queries` (`collection='documents'`)."""

    model_config = ConfigDict(extra="forbid", strict=True)

    query: Annotated[str, Field(min_length=1, max_length=DOCUMENT_QUERY_MAX)]
    state: ListedState = "active"

    @field_validator("query")
    @classmethod
    def _non_blank(cls, value: str) -> str:
        if not normalize_query(value):
            raise ValueError("query must not be blank")
        return value


class DocumentCreator(BaseModel):
    """Who asked for a document, shown only when the viewer may already see them."""

    id: str
    name: str


class DocumentItem(BaseModel):
    """One document summary returned by list and query reads (never a conversation id)."""

    id: str
    title: str
    revision: int
    state: DocumentState
    created_at: datetime
    updated_at: datetime
    created_by: DocumentCreator | None = None
    room: str | None = None
    platform: str


class DocumentDetail(DocumentItem):
    """One document with its checked specification and picture hashes."""

    spec: dict[str, Any]
    media: list[str]


class DocumentRevisionItem(BaseModel):
    """One entry of a document's revision history."""

    revision: int
    title: str
    recorded_at: datetime
    written_by: RevisionWriterKind


class DocumentRevisionDetail(DocumentRevisionItem):
    """One revision snapshot with its checked specification and picture hashes."""

    spec: dict[str, Any]
    media: list[str]


def _to_item(view: DocumentSummaryView) -> DocumentItem:
    return DocumentItem(
        id=view.id,
        title=view.title,
        revision=view.revision,
        state=view.state,
        created_at=view.created_at,
        updated_at=view.updated_at,
        created_by=(
            DocumentCreator(id=view.created_by.id, name=view.created_by.name)
            if view.created_by is not None
            else None
        ),
        room=view.room,
        platform=view.platform,
    )


def _to_detail(view: DocumentDetailView) -> DocumentDetail:
    item = _to_item(view.summary)
    return DocumentDetail(
        **item.model_dump(),
        spec=view.spec,
        media=list(view.media),
    )


def _to_revision_item(view: RevisionSummaryView) -> DocumentRevisionItem:
    return DocumentRevisionItem(
        revision=view.revision,
        title=view.title,
        recorded_at=view.recorded_at,
        written_by=view.written_by,
    )


def _to_revision_detail(view: RevisionDetailView) -> DocumentRevisionDetail:
    return DocumentRevisionDetail(
        revision=view.summary.revision,
        title=view.summary.title,
        recorded_at=view.summary.recorded_at,
        written_by=view.summary.written_by,
        spec=view.spec,
        media=list(view.media),
    )


def _map_page_read(
    read: Read[Page[Any]],
    project: Callable[[Any], Any],
) -> Read[Page[Any]]:
    if read.outcome is not ReadOutcome.OK or read.payload is None:
        return read
    return Read(
        outcome=read.outcome,
        payload=Page(
            items=tuple(project(entry) for entry in read.payload.items),
            order=read.payload.order,
            next_cursor=read.payload.next_cursor,
            complete=read.payload.complete,
        ),
        observed_at=read.observed_at,
        source=read.source,
        scope=read.scope,
        failed_sources=read.failed_sources,
        complete=read.complete,
    )


def _map_item_read(
    read: Read[Any],
    project: Callable[[Any], Any],
) -> Read[Any]:
    if read.outcome is not ReadOutcome.OK or read.payload is None:
        return read
    return Read(
        outcome=read.outcome,
        payload=project(read.payload),
        observed_at=read.observed_at,
        source=read.source,
        scope=read.scope,
        failed_sources=read.failed_sources,
        complete=read.complete,
    )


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
    clock: Callable[[], datetime] = _now_utc,
) -> CollectionRoute[DocumentItem]:
    """Declare the `documents` `documents` collection, query endpoint and `revisions` sub-routes."""
    reads = DocumentReads(
        store=store,
        bindings=bindings,
        named_rooms=named_rooms,
        room_label=room_label,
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
            query=request.params.query,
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
        result = await reads.list_revisions(_viewer_id(request), ref=request.item_id)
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
        item_param="n",
    )

    return CollectionRoute(
        contract=ContractName.DOCUMENTS,
        collection="documents",
        stable_name="documents",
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
