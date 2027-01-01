"""Route declarations for `files/media`: the pictures and videos of the posts a unit holds, with
the people recognised in them, those people sent in its rooms, and the bytes of each."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import Annotated, Any, Literal, TypeVar, cast

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from nora.domain.api import (
    DEFAULT_PAGE_LIMIT,
    PEOPLE,
    PEOPLE_AND_MCP,
    Caller,
    CallerKind,
    ContractName,
    Page,
    Read,
    ReadRequest,
)
from nora.media.adapters.attachments_api import DirectSource, RoomSource
from nora.media.app.gallery import SERVED_TYPES, GalleryReads, Named, ShownMedium
from nora.media.app.whole_gallery import ShownItem, ShownRoomMedium, WholeGallery
from nora.media.domain import sent_media
from nora.media.domain.gallery import decode_blob
from nora.media.domain.sent_media import blob_key
from nora.web.v1 import BlobPayload, BlobRoute, CollectionRoute, PersonRef, RoomRef, open_to_mcp

T = TypeVar("T")
ItemT = TypeVar("ItemT")

_ID_MAX_LENGTH = 128
_WORDS_MAX_LENGTH = 200
_WORDS_MOST = 12

MEDIA_DESCRIPTION = (
    "The pictures and videos Nora holds in a unit, newest first, one row for each: those of posts, "
    "by when each was posted, and those people sent in the rooms the caller may view now and in "
    "the caller's own web chat, by when each was sent. Those of one post or message keep "
    "its order. What was sent before the caller joined a room is among them; one of a message with "
    "a timer or that opens a single time is not, nor one its sender took off again. A page may "
    "hold fewer than `limit` and still have a cursor. With `person`, only those that name them; "
    "somebody nobody may name answers like somebody who is in none, and nobody is named in what "
    "was sent in a room. With `room`, only that room's; one the caller may not view answers like "
    "one that does not exist."
)


@open_to_mcp("unit", "room", "since", "until")
class MediaListParams(BaseModel):
    """Typed query parameters for `GET /v1/files/media`: one unit, and what narrows it. A row
    is in the window when it was posted or sent from `since` on and before `until`."""

    model_config = ConfigDict(extra="forbid")

    unit: Annotated[str, Field(min_length=1, max_length=_ID_MAX_LENGTH)]
    person: Annotated[str, Field(min_length=1, max_length=_ID_MAX_LENGTH)] | None = Field(
        None, description="Nora's own id of somebody named in the picture.")
    room: Annotated[str, Field(min_length=1, max_length=_ID_MAX_LENGTH)] | None = Field(
        None, description="A room's id, as the list of rooms gives it.")
    since: AwareDatetime | None = Field(None, description=(
        "The earliest time it was posted or sent; that time itself is included."))
    until: AwareDatetime | None = Field(None, description=(
        "The time before which it was posted or sent; that time itself is not included."))

    @field_validator("unit", "person", "room")
    @classmethod
    def _an_id(cls, value: str | None) -> str | None:
        if value is not None and (not value.strip() or value != value.strip() or "\x00" in value):
            raise ValueError("an id is trimmed and not blank")
        return value

    @model_validator(mode="after")
    def _a_window(self) -> MediaListParams:
        if self.since is not None and self.until is not None and self.since >= self.until:
            raise ValueError("a window ends after it starts")
        return self


@open_to_mcp("words")
class MediaQueryParams(MediaListParams):
    """Typed search filter for `POST /v1/files/queries` (`collection='media'`): every word is in
    the `caption` or the `reading` that the item itself gives. A page looks through a bounded
    number of pictures, so it may be short or empty and still have a cursor: follow it."""

    words: Annotated[str, Field(min_length=1, max_length=_WORDS_MAX_LENGTH)]

    @field_validator("words")
    @classmethod
    def _searchable(cls, value: str) -> str:
        if not 1 <= len(value.split()) <= _WORDS_MOST:
            raise ValueError(f"words holds 1 to {_WORDS_MOST} words")
        if "\x00" in value:
            raise ValueError("words holds a character no stored text can hold")
        return value


class PostSource(BaseModel):
    """The post a picture or video came with."""

    kind: Literal["post"]
    network: str
    posted_by: PersonRef | None = Field(
        None, description="Who posted it; null when they can no longer be named.")


@open_to_mcp("key", "hash", "width", "height")
class MediaCopy(BaseModel):
    """The small copy: a WebP still, upright, at most 640 pixels on its long side."""

    key: str
    hash: str
    width: int
    height: int


class MediaFile(BaseModel):
    """The picture or video itself; its measures are the item's own."""

    key: str
    hash: str
    media_type: str
    size: int
    width: int | None = None
    height: int | None = None


@open_to_mcp("id", "kind", "shared_at", "width", "height", "source", "small", "seconds")
class MediaItem(BaseModel):
    """One picture or video, as the signed-in person may see it."""

    id: str
    kind: Literal["picture", "video"]
    shared_at: datetime = Field(
        description="When it was posted or sent, never when it was taken, which Nora does not "
                    "know.")
    width: int | None = Field(
        None, description="Of the picture upright; null while nobody has measured it.")
    height: int | None = Field(
        None, description="Of the picture upright; null while nobody has measured it.")
    source: Annotated[
        PostSource | RoomSource | DirectSource, Field(discriminator="kind"),
    ] = Field(description=(
        "Where it came from, told apart by `kind`. Other kinds may come; ignore one you do "
        "not know."))
    small: MediaCopy | None = Field(
        None, description="Null while there is none, or when none can be made.")
    seconds: float | None = Field(
        None, description="A video's length; null for a picture or when unknown.")
    people: list[PersonRef] = Field(
        description="The people Nora is sure are in it and who may be named. In a list they are "
                    "left out of what was sent in a room: open it for them.")


@open_to_mcp("reading")
class MediaDetail(MediaItem):
    """A picture or video with its own bytes, its post's caption and what Nora says it shows."""

    full: MediaFile | None = Field(None, description="Null when `withheld` says why.")
    withheld: Literal["type", "may_tell_where"] | None = Field(None, description=(
        "`type`: a browser is not sent such a file, as with HEIC. `may_tell_where`: it was sent in "
        "a shared room and may say where it was taken, as any video there and a picture that still "
        "holds its camera's notes. Other reasons may come."))
    reading: str | None = None
    caption: str | None = None
    faces_sought: bool = Field(description=(
        "Whether Nora looks for faces in a picture like this one. False for a video, for what was "
        "sent in a direct room or in one that just anyone may see or speak in, and for what was "
        "sent in another while she names nobody there or from before she did: marks that are then "
        "not complete are no fault, and never say that nobody is there."))


def _person(found: Named) -> PersonRef:
    return PersonRef(id=found.id, name=found.name)


def _source(shown: ShownItem) -> PostSource | RoomSource | DirectSource:
    if isinstance(shown, ShownMedium):
        return PostSource(kind="post", network=shown.medium.network,
                          posted_by=_person(shown.poster) if shown.poster else None)
    if shown.room is None:
        return DirectSource(kind="direct")
    return RoomSource(kind="room", room=RoomRef(id=shown.room.id, name=shown.room.name))


def _fields(shown: ShownItem) -> dict[str, Any]:
    medium, small = shown.medium, shown.medium.small
    key, at, copy, people = (
        (shown.medium.key.encode(), shown.medium.shared_at, shown.medium.key.blob("small"),
         shown.people) if isinstance(shown, ShownMedium) else
        (shown.medium.file.key.encode(), shown.medium.file.sent_at,
         blob_key(shown.medium.file.key, "small"), shown.people))
    return {
        "id": key,
        "kind": "video" if medium.is_video else "picture",
        "shared_at": at,
        "width": medium.width,
        "height": medium.height,
        "source": _source(shown),
        "small": MediaCopy(key=copy, hash=small.sha256, width=small.width,
                           height=small.height) if small else None,
        "seconds": medium.seconds,
        "people": [_person(p) for p in people],
    }


def _to_item(shown: ShownItem) -> MediaItem:
    return MediaItem(**_fields(shown))


def _full(shown: ShownItem) -> MediaFile | None:
    medium = shown.medium
    if isinstance(shown, ShownMedium):
        key = shown.medium.key.blob("full") if medium.media_type in SERVED_TYPES else None
        sha256, size = shown.medium.sha256, shown.medium.size
    else:
        key, sha256, size = shown.full, shown.medium.file.sha256, shown.medium.file.size
    return None if key is None else MediaFile(
        key=key, hash=sha256, media_type=medium.media_type, size=size, width=medium.width,
        height=medium.height)


def _to_detail(shown: ShownItem) -> MediaDetail:
    full = _full(shown)
    withheld: Literal["type", "may_tell_where"] | None = None if full is not None else (
        "may_tell_where" if isinstance(shown, ShownRoomMedium) and shown.may_tell_where
        else "type")
    return MediaDetail(
        **_fields(shown), reading=shown.reading, full=full, withheld=withheld,
        caption=shown.caption if isinstance(shown, ShownMedium) else None,
        faces_sought=not shown.medium.is_video if isinstance(shown, ShownMedium)
        else shown.faces_sought)


def mapped(read: Read[T], project: Callable[[T], ItemT]) -> Read[ItemT]:
    payload = None if read.payload is None else project(read.payload)
    return cast("Read[ItemT]", replace(cast("Any", read), payload=payload))


def _viewer(caller: Caller) -> str:
    if caller.person_id is None:
        raise ValueError("the gallery requires a person caller")
    return caller.person_id


def _callers(reads: GalleryReads | WholeGallery) -> frozenset[CallerKind]:
    return PEOPLE if reads.for_outside() is None else PEOPLE_AND_MCP


def _readers(
    reads: GalleryReads | WholeGallery,
) -> Callable[[Caller], GalleryReads | WholeGallery]:
    outside = reads.for_outside()

    def _of(caller: Caller) -> GalleryReads | WholeGallery:
        if not caller.outside:
            return reads
        if outside is None:
            raise PermissionError("no picture here is opened to an MCP client")
        return outside

    return _of


def media_route(reads: GalleryReads | WholeGallery) -> CollectionRoute[MediaItem]:
    """Declare the `files` contract's `media` collection and its query."""
    readers = _readers(reads)

    async def _list(request: ReadRequest) -> Read[Page[MediaItem]]:
        params = request.params
        if not isinstance(params, MediaListParams):
            raise TypeError("list_media requires MediaListParams")
        found = await readers(request.caller).list_media(
            _viewer(request.caller), unit=params.unit, person=params.person, since=params.since,
            until=params.until, cursor=request.cursor, room=params.room,
            words=params.words if isinstance(params, MediaQueryParams) else "",
            limit=request.limit if request.limit is not None else DEFAULT_PAGE_LIMIT)
        return mapped(found, lambda page: cast("Page[MediaItem]", replace(
            cast("Any", page), items=tuple(_to_item(shown) for shown in page.items))))

    async def _item(request: ReadRequest) -> Read[MediaDetail]:
        if request.item_id is None:
            raise TypeError("get_media requires an item id")
        return mapped(
            await readers(request.caller).get_medium(
                _viewer(request.caller), request.item_id), _to_detail)

    return CollectionRoute(
        contract=ContractName.FILES,
        collection="media",
        stable_name="media",
        summary="List the pictures and videos Nora holds in a unit.",
        item_name="picture or video",
        item_type=MediaItem,
        detail_type=MediaDetail,
        callers=_callers(reads),
        list_handler=_list,
        item_handler=_item,
        query_type=MediaListParams,
        paged=True,
        query_body_type=MediaQueryParams,
        query_handler=_list,
        description=MEDIA_DESCRIPTION,
    )


def is_media_blob_key(key: str) -> bool:
    """Whether `key` is one the gallery gave out, among the keys of the `files` contract."""
    return decode_blob(key) is not None or sent_media.decode_blob(key) is not None


def media_blob_route(reads: GalleryReads | WholeGallery) -> BlobRoute:
    """Declare the bytes of a picture or video and of its small copy."""
    readers = _readers(reads)

    async def _get(caller: Caller, key: str) -> Read[BlobPayload]:
        found = await readers(caller).get_blob(_viewer(caller), key)
        return mapped(found, lambda opened: BlobPayload(
            media_type=opened.media_type, content=opened.blob))

    return BlobRoute(
        contract=ContractName.FILES,
        stable_name="media_blobs",
        callers=_callers(reads),
        media_types=SERVED_TYPES,
        handler=_get,
    )
