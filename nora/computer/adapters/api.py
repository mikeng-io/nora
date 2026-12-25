"""Route declarations for what the computer made, in the `files` contract of Nora's v1 API."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, TypeVar, cast

from pydantic import BaseModel, ConfigDict, Field

from nora.computer.app.export_reads import (
    ExportReads,
    ExportView,
    NamedRooms,
    PrimaryRoom,
    RoomLabel,
    encode_export_key,
)
from nora.domain.api import (
    DEFAULT_PAGE_LIMIT,
    Caller,
    CallerKind,
    ContractName,
    Page,
    Read,
    ReadRequest,
)
from nora.domain.blobs import CheckedBlobs
from nora.domain.computer_exports import EXPORT_MEDIA_TYPES, ComputerExportStore, export_ref
from nora.web.v1 import BlobPayload, BlobRoute, CollectionRoute, RoomRef

T = TypeVar("T")
ItemT = TypeVar("ItemT")


def _now_utc() -> datetime:
    return datetime.now(UTC)


class ExportListParams(BaseModel):
    """Typed query parameters for `GET /v1/files/exports`."""

    model_config = ConfigDict(extra="forbid")

    room: Annotated[str, Field(min_length=1, max_length=128)] | None = Field(None, description=(
        "Only this room's, by its id as `GET /v1/management/rooms` gives it."))


class ExportItem(BaseModel):
    """One file Nora sent in a room. Never the room's chat id or the workspace path."""

    id: str
    kind: Literal["chat", "link"]
    title: str
    media_type: str
    size: int
    platform: str
    room: RoomRef | None = None
    created_at: datetime
    revised: bool


class ExportBlobRef(BaseModel):
    """Opaque blob key and content hash of an export's current content."""

    key: str
    hash: str


class ExportDetail(ExportItem):
    """One export with the key its bytes are read under."""

    blob: ExportBlobRef


def _item_fields(view: ExportView) -> dict[str, Any]:
    export = view.export
    return {
        "id": export_ref(export),
        "kind": export.destination,
        "title": export.title,
        "media_type": export.media_type,
        "size": export.size_bytes,
        "platform": export.platform,
        "room": RoomRef(id=view.room.id, name=view.room.name) if view.room else None,
        "created_at": export.created_at,
        "revised": export.revised,
    }


def _to_item(view: ExportView) -> ExportItem:
    return ExportItem(**_item_fields(view))


def _to_detail(view: ExportView) -> ExportDetail:
    export = view.export
    return ExportDetail(
        **_item_fields(view),
        blob=ExportBlobRef(
            key=encode_export_key(export_ref(export), export.sha256), hash=export.sha256,
        ),
    )


def _map_read(read: Read[T], project: Callable[[T], ItemT]) -> Read[ItemT]:
    payload = project(read.payload) if read.payload is not None else None
    mapped: Read[ItemT] = replace(cast("Any", read), payload=payload)
    return mapped


def _map_page(page: Page[ExportView]) -> Page[ExportItem]:
    mapped: Page[ExportItem] = replace(
        cast("Any", page), items=tuple(_to_item(view) for view in page.items),
    )
    return mapped


def _viewer_id(caller: Caller) -> str:
    if caller.person_id is None:
        raise ValueError("computer exports require a person caller")
    return caller.person_id


def computer_exports_route(
    *,
    store: ComputerExportStore,
    named_rooms: NamedRooms,
    room_label: RoomLabel | None = None,
    primary_room: PrimaryRoom | None = None,
    clock: Callable[[], datetime] = _now_utc,
) -> CollectionRoute[ExportItem]:
    """Declare the `documents` `exports` collection."""
    reads = ExportReads(
        store=store, named_rooms=named_rooms, room_label=room_label,
        primary_room=primary_room, clock=clock,
    )

    async def _list(request: ReadRequest) -> Read[Page[ExportItem]]:
        params = request.params
        result = await reads.list_exports(
            _viewer_id(request.caller),
            room=params.room if isinstance(params, ExportListParams) else None,
            cursor=request.cursor,
            limit=request.limit if request.limit is not None else DEFAULT_PAGE_LIMIT,
        )
        return _map_read(result, _map_page)

    async def _get(request: ReadRequest) -> Read[ExportDetail]:
        if request.item_id is None:
            raise ValueError("get_export requires item_id")
        result = await reads.get_export(_viewer_id(request.caller), ref=request.item_id)
        return _map_read(result, _to_detail)

    return CollectionRoute(
        contract=ContractName.FILES,
        collection="exports",
        stable_name="computer_exports",
        summary="List the files from Nora's computer that she sent in rooms the caller may view.",
        item_type=ExportItem,
        detail_type=ExportDetail,
        callers=frozenset({CallerKind.PERSON}),
        list_handler=_list,
        item_handler=_get,
        query_type=ExportListParams,
        paged=True,
    )


def computer_exports_blob_route(
    *,
    store: ComputerExportStore,
    named_rooms: NamedRooms,
    blobs: CheckedBlobs | None = None,
    clock: Callable[[], datetime] = _now_utc,
) -> BlobRoute:
    """Declare how an export's bytes are read. It shares the `documents` blob path, so the
    composition root gathers it with that contract's other owner."""
    reads = ExportReads(store=store, named_rooms=named_rooms, blobs=blobs, clock=clock)

    async def _get_blob(caller: Caller, key: str) -> Read[BlobPayload]:
        result = await reads.get_blob(_viewer_id(caller), key)
        return _map_read(
            result,
            lambda file: BlobPayload(
                media_type=file.media_type, content=file.blob,
                filename=file.filename, attachment=not file.inline, name=file.name,
            ),
        )

    return BlobRoute(
        contract=ContractName.FILES,
        stable_name="computer_export_blobs",
        callers=frozenset({CallerKind.PERSON}),
        media_types=EXPORT_MEDIA_TYPES,
        handler=_get_blob,
    )
