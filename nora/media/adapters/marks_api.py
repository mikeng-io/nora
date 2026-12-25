"""Route declarations for the marks on a picture and for a person's own face references."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import Annotated, Any, Literal, TypeVar, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator

from nora.domain.api import Caller, CallerKind, ContractName, Page, Read, ReadRequest
from nora.media.adapters.gallery_api import MediaCopy, mapped, media_route
from nora.media.app.marks import MarkReads, OwnReference, ShownMark
from nora.media.app.own_face import Gallery
from nora.web.v1 import CollectionRoute, PersonRef, SubCollectionRoute

T = TypeVar("T")
ItemT = TypeVar("ItemT")

_ID_MAX_LENGTH = 128

REFERENCES_DESCRIPTION = (
    "The pictures Nora learned the caller's own face from in one unit, newest first. Another "
    "person's are never listed. Given to a person's own session only."
)


class MarkBox(BaseModel):
    """Where a face is, in fractions of the picture's width and height as it is shown upright."""

    x: float
    y: float
    width: float
    height: float


class MediaMark(BaseModel):
    """One face in a picture, or somebody named in the post whose face was not found. An
    `unnamed` face never says why it has no name. Given to a person's own session only."""

    id: str
    state: Literal["recognised", "confirmed", "maybe_you", "unnamed"] = Field(description=(
        "`recognised`: Nora is sure of who it is. `confirmed`: the caller said that it is them; "
        "everybody else is told `recognised`. `maybe_you`: it may be the caller, and nobody "
        "else is told so. Other states may come; show one you do not know as its `person` says."))
    person: PersonRef | None = Field(None, description="Null for `unnamed`.")
    box: MarkBox | None = Field(
        None, description="Null when the face was not found again, as always in a video.")
    at_second: float | None = Field(
        None, description="The moment in a video; null for a picture, and in a video for now.")


class FaceReferenceItem(BaseModel):
    """One picture the caller's face was learned from."""

    id: str
    unit: str
    learned_from_at: datetime = Field(description="When the picture was posted.")
    confirmed: bool = Field(description="Whether the caller said themselves that it shows them.")
    small: MediaCopy | None = Field(
        None, description="Null when there is none, or when the caller may not see the picture.")


class ReferenceListParams(BaseModel):
    """Typed query parameters for `GET /v1/files/references`: one unit."""

    model_config = ConfigDict(extra="forbid")

    unit: Annotated[str, Field(min_length=1, max_length=_ID_MAX_LENGTH)]

    @field_validator("unit")
    @classmethod
    def _an_id(cls, value: str) -> str:
        if not value.strip() or value != value.strip() or "\x00" in value:
            raise ValueError("an id is trimmed and not blank")
        return value


def _to_mark(shown: ShownMark) -> MediaMark:
    box = shown.box
    return MediaMark(
        id=shown.id, state=shown.state,
        person=PersonRef(id=shown.person.id, name=shown.person.name) if shown.person else None,
        box=MarkBox(x=box.x, y=box.y, width=box.width, height=box.height) if box else None,
        at_second=None)


def _to_reference(own: OwnReference) -> FaceReferenceItem:
    small = None
    if own.picture is not None:
        medium, copy = own.picture
        small = MediaCopy(key=medium.key.blob("small"), hash=copy.sha256, width=copy.width,
                          height=copy.height)
    return FaceReferenceItem(
        id=str(own.held.id), unit=own.held.unit, learned_from_at=own.held.face.source_at,
        confirmed=own.held.face.confirmed, small=small)


def _page(read: Read[Page[T]], project: Any) -> Read[Page[ItemT]]:
    return mapped(read, lambda page: cast("Page[ItemT]", replace(
        cast("Any", page), items=tuple(project(row) for row in page.items))))


def own_session(caller: Caller) -> str | None:
    """Who asks in their own session, or None for a client that signed in for them."""
    # A client sign-in carries no session, and no outside client may hold a possible match, or
    # what was learned of a face.
    return caller.person_id if caller.session_id is not None else None


def _marks_route(marks: MarkReads) -> SubCollectionRoute[MediaMark]:
    async def _list(request: ReadRequest) -> Read[Page[MediaMark]]:
        if request.item_id is None:
            raise TypeError("list_media_marks requires an item id")
        return _page(await marks.marks(own_session(request.caller), request.item_id), _to_mark)

    return SubCollectionRoute(
        name="marks", stable_name="media_marks", item_type=MediaMark, list_handler=_list)


def _references_route(marks: MarkReads) -> CollectionRoute[FaceReferenceItem]:
    async def _list(request: ReadRequest) -> Read[Page[FaceReferenceItem]]:
        params = request.params
        if not isinstance(params, ReferenceListParams):
            raise TypeError("list_references requires ReferenceListParams")
        return _page(
            await marks.references(own_session(request.caller), params.unit), _to_reference)

    return CollectionRoute(
        contract=ContractName.FILES, collection="references", stable_name="references",
        summary="List the pictures Nora learned the caller's own face from.",
        item_type=FaceReferenceItem, callers=frozenset({CallerKind.PERSON}), list_handler=_list,
        query_type=ReferenceListParams, description=REFERENCES_DESCRIPTION)


def gallery_routes(gallery: Gallery) -> tuple[CollectionRoute[Any], ...]:
    """The `files` contract's `media`, with the marks on a picture below it, and `references`."""
    return (replace(media_route(gallery.reads), sub_collection=_marks_route(gallery.marks)),
            _references_route(gallery.marks))
