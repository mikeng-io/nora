"""Route declarations for `files/attachments`: the files people sent in rooms, other than pictures
and videos, and the bytes of each."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import Annotated, Any, Literal, TypeVar, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator

from nora.domain.api import (
    DEFAULT_PAGE_LIMIT,
    Caller,
    CallerKind,
    ContractName,
    Page,
    Read,
    ReadRequest,
)
from nora.media.app.attachments import AttachmentReads, ShownFile
from nora.media.domain.attachments import SERVED_TYPES, decode_blob
from nora.web.v1 import BlobPayload, BlobRoute, CollectionRoute, PersonRef, RoomRef

T = TypeVar("T")
ItemT = TypeVar("ItemT")

_ID_MAX_LENGTH = 128

ATTACHMENTS_DESCRIPTION = (
    "The files people sent in the rooms of a unit that the caller may view now, and in the "
    "caller's own direct rooms there, newest first by when each was sent. Pictures and videos are "
    "not among them, nor are the files of a message with a timer or that opens a single time, nor "
    "one its sender took off again. A page may hold fewer than `limit` and still have a cursor. "
    "With `room`, only that room's; one the caller may not view answers like one that does not "
    "exist."
)


class AttachmentListParams(BaseModel):
    """Typed query parameters for `GET /v1/files/attachments`: one unit, and one room of it."""

    model_config = ConfigDict(extra="forbid")

    unit: Annotated[str, Field(min_length=1, max_length=_ID_MAX_LENGTH)]
    room: Annotated[str, Field(min_length=1, max_length=_ID_MAX_LENGTH)] | None = Field(
        None, description="A room's id, as `GET /v1/management/rooms` gives it.")

    @field_validator("unit", "room")
    @classmethod
    def _an_id(cls, value: str | None) -> str | None:
        if value is not None and (not value.strip() or value != value.strip() or "\x00" in value):
            raise ValueError("an id is trimmed and not blank")
        return value


class RoomSource(BaseModel):
    """The group room a file was sent in."""

    kind: Literal["room"]
    room: RoomRef


class DirectSource(BaseModel):
    """A direct room of the caller's own."""

    kind: Literal["direct"]


class AttachmentBlob(BaseModel):
    """The file's bytes. A shared room's is a download, `application/octet-stream` unless its bytes
    prove a type no browser runs, and not sent when it is a picture or a video. A direct room's is
    sent as its message in `graph` `messages` sends it, under the same key."""

    key: str = Field(description="What its bytes are read under. It grants nothing.")
    hash: str
    media_type: str = Field(
        description="What the sender's app called it, which may be wrong; empty when unknown, or "
                    "when it is no plain type.")
    size: int


class AttachmentItem(BaseModel):
    """One file somebody sent."""

    id: str
    name: str | None = Field(None, description=(
        "As its sender named it. Null when it had no name, or one that holds what nobody is "
        "shown, such as a phone number."))
    sent_at: datetime
    sent_by: PersonRef | None = Field(
        None, description="Null when Nora does not know them, or they can no longer be named.")
    source: Annotated[RoomSource | DirectSource, Field(discriminator="kind")] = Field(description=(
        "Where it was sent, told apart by `kind`. Other kinds may come; ignore one you do not "
        "know."))
    blob: AttachmentBlob


def _to_item(shown: ShownFile) -> AttachmentItem:
    file, sender, room = shown.file, shown.sender, shown.room
    return AttachmentItem(
        id=file.key.encode(), name=shown.name, sent_at=file.sent_at,
        sent_by=PersonRef(id=sender.id, name=sender.name) if sender is not None else None,
        source=DirectSource(kind="direct") if room is None
        else RoomSource(kind="room", room=RoomRef(id=room.id, name=room.name)),
        blob=AttachmentBlob(key=shown.key, hash=file.sha256,
                            media_type=shown.media_type, size=file.size))


def _mapped(read: Read[T], project: Callable[[T], ItemT]) -> Read[ItemT]:
    payload = None if read.payload is None else project(read.payload)
    return cast("Read[ItemT]", replace(cast("Any", read), payload=payload))


def _viewer(caller: Caller) -> str:
    if caller.person_id is None:
        raise ValueError("the files people sent require a person caller")
    return caller.person_id


def attachments_route(reads: AttachmentReads) -> CollectionRoute[AttachmentItem]:
    """Declare the `files` contract's `attachments` collection."""

    async def _list(request: ReadRequest) -> Read[Page[AttachmentItem]]:
        params = request.params
        if not isinstance(params, AttachmentListParams):
            raise TypeError("list_attachments requires AttachmentListParams")
        found = await reads.list_files(
            _viewer(request.caller), unit=params.unit, room=params.room, cursor=request.cursor,
            limit=request.limit if request.limit is not None else DEFAULT_PAGE_LIMIT)
        return _mapped(found, lambda page: cast("Page[AttachmentItem]", replace(
            cast("Any", page), items=tuple(_to_item(shown) for shown in page.items))))

    async def _item(request: ReadRequest) -> Read[AttachmentItem]:
        if request.item_id is None:
            raise TypeError("get_attachment requires an item id")
        return _mapped(
            await reads.get_file(_viewer(request.caller), request.item_id), _to_item)

    return CollectionRoute(
        contract=ContractName.FILES,
        collection="attachments",
        stable_name="attachments",
        summary="List the files people sent in a unit, pictures and videos aside.",
        item_type=AttachmentItem,
        callers=frozenset({CallerKind.PERSON}),
        list_handler=_list,
        item_handler=_item,
        query_type=AttachmentListParams,
        paged=True,
        description=ATTACHMENTS_DESCRIPTION,
    )


def is_attachment_blob_key(key: str) -> bool:
    """Whether `key` is one this collection gave out, among the keys of the `files` contract."""
    return decode_blob(key) is not None


def attachment_blob_route(reads: AttachmentReads) -> BlobRoute:
    """Declare the bytes of a file somebody sent in a shared room, which are always a download."""

    async def _get(caller: Caller, key: str) -> Read[BlobPayload]:
        return _mapped(await reads.get_blob(_viewer(caller), key), lambda opened: BlobPayload(
            media_type=opened.media_type, content=opened.blob, filename=opened.filename,
            attachment=True, name=opened.name))

    return BlobRoute(
        contract=ContractName.FILES,
        stable_name="attachment_blobs",
        callers=frozenset({CallerKind.PERSON}),
        media_types=SERVED_TYPES,
        handler=_get,
    )
