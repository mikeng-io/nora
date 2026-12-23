"""Route declarations for `files/media`: the pictures and videos of the posts a unit holds, with
the people recognised in them, and the bytes of each."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import Annotated, Any, Literal, TypeVar, cast

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from nora.domain.api import (
    DEFAULT_PAGE_LIMIT,
    Caller,
    CallerKind,
    ContractName,
    Page,
    Read,
    ReadRequest,
)
from nora.media.app.gallery import SERVED_TYPES, GalleryReads, Named, ShownMedium
from nora.media.domain.gallery import decode_blob
from nora.web.v1 import BlobPayload, BlobRoute, CollectionRoute

T = TypeVar("T")
ItemT = TypeVar("ItemT")

_ID_MAX_LENGTH = 128
_WORDS_MAX_LENGTH = 200
_WORDS_MOST = 12

MEDIA_DESCRIPTION = (
    "The pictures and videos of the posts Nora holds in a unit, newest first by when each was "
    "posted, one row for each picture or video; those of one post keep its order. With `person`, "
    "only those that name them; somebody nobody may name answers like somebody who is in none."
)


class MediaListParams(BaseModel):
    """Typed query parameters for `GET /v1/files/media`: one unit, and what narrows it. A row
    is in the window when it was posted from `since` on and before `until`."""

    model_config = ConfigDict(extra="forbid")

    unit: Annotated[str, Field(min_length=1, max_length=_ID_MAX_LENGTH)]
    person: Annotated[str, Field(min_length=1, max_length=_ID_MAX_LENGTH)] | None = Field(
        None, description="Nora's own id of somebody named in the picture.")
    since: AwareDatetime | None = Field(
        None, description="The earliest time it was posted; that time itself is included.")
    until: AwareDatetime | None = Field(
        None, description="The time before which it was posted; that time itself is not included.")

    @field_validator("unit", "person")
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


class MediaPerson(BaseModel):
    """Somebody who may be named now, by Nora's own id."""

    id: str
    name: str


class PostSource(BaseModel):
    """The post a picture or video came with."""

    kind: Literal["post"]
    network: str
    poster: MediaPerson | None = Field(
        None, description="Who posted it; null when they can no longer be named.")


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


class MediaItem(BaseModel):
    """One picture or video, as the signed-in person may see it."""

    id: str
    kind: Literal["picture", "video"]
    shared_at: datetime = Field(
        description="When it was posted, never when it was taken, which Nora does not know.")
    width: int | None = Field(
        None, description="Of the picture upright; null while nobody has measured it.")
    height: int | None = Field(
        None, description="Of the picture upright; null while nobody has measured it.")
    source: PostSource = Field(description=(
        "Where it came from, told apart by `kind`. Other kinds may come; ignore one you do "
        "not know."))
    small: MediaCopy | None = Field(
        None, description="Null while there is none, or when none can be made.")
    seconds: float | None = Field(
        None, description="A video's length; null for a picture or when unknown.")
    people: list[MediaPerson] = Field(
        description="The people Nora is sure are in it and who may be named.")


class MediaDetail(MediaItem):
    """A picture or video with its own bytes, its post's caption and what Nora says it shows."""

    full: MediaFile | None = Field(
        None, description="Null when it is of a type a browser is not sent, such as HEIC.")
    reading: str | None = None
    caption: str | None = None


def _person(found: Named) -> MediaPerson:
    return MediaPerson(id=found.id, name=found.name)


def _fields(shown: ShownMedium) -> dict[str, Any]:
    medium, small = shown.medium, shown.medium.small
    return {
        "id": medium.key.encode(),
        "kind": "video" if medium.is_video else "picture",
        "shared_at": medium.shared_at,
        "width": medium.width,
        "height": medium.height,
        "source": PostSource(kind="post", network=medium.network,
                             poster=_person(shown.poster) if shown.poster else None),
        "small": MediaCopy(key=medium.key.blob("small"), hash=small.sha256, width=small.width,
                           height=small.height) if small else None,
        "seconds": medium.seconds,
        "people": [_person(p) for p in shown.people],
    }


def _to_item(shown: ShownMedium) -> MediaItem:
    return MediaItem(**_fields(shown))


def _to_detail(shown: ShownMedium) -> MediaDetail:
    medium = shown.medium
    full = MediaFile(
        key=medium.key.blob("full"), hash=medium.sha256, media_type=medium.media_type,
        size=medium.size, width=medium.width, height=medium.height)
    return MediaDetail(
        **_fields(shown), reading=shown.reading, caption=shown.caption,
        full=full if medium.media_type in SERVED_TYPES else None)


def _mapped(read: Read[T], project: Callable[[T], ItemT]) -> Read[ItemT]:
    payload = None if read.payload is None else project(read.payload)
    return cast("Read[ItemT]", replace(cast("Any", read), payload=payload))


def _viewer(caller: Caller) -> str:
    if caller.person_id is None:
        raise ValueError("the gallery requires a person caller")
    return caller.person_id


def media_route(reads: GalleryReads) -> CollectionRoute[MediaItem]:
    """Declare the `files` contract's `media` collection and its query."""

    async def _list(request: ReadRequest) -> Read[Page[MediaItem]]:
        params = request.params
        if not isinstance(params, MediaListParams):
            raise TypeError("list_media requires MediaListParams")
        found = await reads.list_media(
            _viewer(request.caller), unit=params.unit, person=params.person, since=params.since,
            until=params.until, cursor=request.cursor,
            words=params.words if isinstance(params, MediaQueryParams) else "",
            limit=request.limit if request.limit is not None else DEFAULT_PAGE_LIMIT)
        return _mapped(found, lambda page: cast("Page[MediaItem]", replace(
            cast("Any", page), items=tuple(_to_item(shown) for shown in page.items))))

    async def _item(request: ReadRequest) -> Read[MediaDetail]:
        if request.item_id is None:
            raise TypeError("get_media requires an item id")
        return _mapped(
            await reads.get_medium(_viewer(request.caller), request.item_id), _to_detail)

    return CollectionRoute(
        contract=ContractName.FILES,
        collection="media",
        stable_name="media",
        item_type=MediaItem,
        detail_type=MediaDetail,
        callers=frozenset({CallerKind.PERSON}),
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
    return decode_blob(key) is not None


def media_blob_route(reads: GalleryReads) -> BlobRoute:
    """Declare the bytes of a picture or video and of its small copy."""

    async def _get(caller: Caller, key: str) -> Read[BlobPayload]:
        return _mapped(await reads.get_blob(_viewer(caller), key), lambda opened: BlobPayload(
            media_type=opened.media_type, content=opened.blob))

    return BlobRoute(
        contract=ContractName.FILES,
        stable_name="media_blobs",
        callers=frozenset({CallerKind.PERSON}),
        media_types=SERVED_TYPES,
        handler=_get,
    )
