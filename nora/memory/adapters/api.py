"""Route declaration for `graph` `claims` on Nora's v1 API."""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, TypeVar, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator

from nora.domain.api import (
    PEOPLE_AND_MCP,
    ByCaller,
    ContractName,
    NamedRoom,
    Page,
    Read,
    ReadRequest,
)
from nora.domain.managed_ports import BindingStore
from nora.domain.sent import SentKind, SentPicture, SentPictures, SentThing
from nora.memory.app.api_reads import ActivePerson
from nora.memory.app.subject_claims import (
    DEFAULT_READ_TIMEOUT_SECONDS,
    ClaimPart,
    ClaimReasoning,
    ClaimState,
    ClaimVerdict,
    PrimaryRoom,
    RoomLabel,
    ShownClaim,
    SubjectClaimReads,
    SubjectClaimsRead,
    TextScreen,
    ViewerAccess,
)
from nora.memory.domain.graph import Confidence
from nora.web.v1 import CollectionRoute, PersonRef, RoomRef, open_to_mcp

T = TypeVar("T")
ItemT = TypeVar("ItemT")

UNIT_MAX_LENGTH = 128

log = logging.getLogger(__name__)


def _now_utc() -> datetime:
    return datetime.now(UTC)


@open_to_mcp("unit")
class ClaimListParams(BaseModel):
    """Typed query parameters for `GET /v1/graph/claims`."""

    model_config = ConfigDict(extra="forbid")

    unit: Annotated[str, Field(min_length=1, max_length=UNIT_MAX_LENGTH)]

    @field_validator("unit")
    @classmethod
    def _valid_unit(cls, value: str) -> str:
        if not value.strip() or value != value.strip() or "\x00" in value:
            raise ValueError("unit must be a trimmed non-blank identifier")
        return value


class AttachedCopy(BaseModel):
    """The small copy: a WebP still, upright, read under its `key` as any file is."""

    key: str
    hash: str
    width: int
    height: int


class AttachedPicture(BaseModel):
    """A picture or video that came with a message, as `GET /v1/files/media/{id}` gives it."""

    id: str
    kind: Literal["picture", "video"]
    width: int | None = Field(None, description="Of the picture upright; null while unknown.")
    height: int | None = Field(None, description="Of the picture upright; null while unknown.")
    seconds: float | None = Field(None, description="A video's length; null when unknown.")
    small: AttachedCopy | None = Field(None, description="Null while there is none.")


@open_to_mcp("kind", "description")
class SentWith(BaseModel):
    """A picture, a voice message or a file that came with a message."""

    kind: SentKind
    description: str | None = Field(None, description=(
        "What it shows, in Nora's words; null while that is not known."))
    picture: AttachedPicture | None = Field(None, description=(
        "The picture or video itself; null for anything else, and for one that is not held any "
        "more or that the caller is not shown. A thread and a `holdings` row with words give it."))


Pictures = Mapping[tuple[str, str], SentPicture]


def attached_picture(thing: SentThing, found: Pictures | None) -> AttachedPicture | None:
    one = found.get((thing.carrier, thing.handle)) if found else None
    if one is None:
        return None
    small = None if one.small is None else AttachedCopy(
        key=one.small[0], hash=one.small[1], width=one.small[2], height=one.small[3])
    return AttachedPicture(
        id=one.id, kind="video" if one.is_video else "picture", width=one.width,
        height=one.height, seconds=one.seconds, small=small)


def sent_with(things: Iterable[SentThing], found: Pictures | None = None) -> list[SentWith]:
    return [SentWith(kind=thing.kind, description=thing.description,
                     picture=attached_picture(thing, found)) for thing in things]


async def with_pictures(
    pictures: SentPictures | None, viewer: str, read: Read[Any], things: Iterable[SentThing],
) -> tuple[Read[Any], Pictures]:
    """What `viewer` is shown of the pictures among `things`; when that cannot be told now, the
    read keeps its words and says that it is not complete."""
    asked = {(thing.carrier, thing.handle) for thing in things if thing.carrier and thing.handle}
    if pictures is None or not asked:
        return read, {}
    try:
        async with asyncio.timeout(DEFAULT_READ_TIMEOUT_SECONDS / 2):  # Words are not kept waiting.
            return read, await pictures(viewer, asked)
    except Exception as exc:  # noqa: BLE001 — never log a viewer, a message or a handle
        log.warning("pictures of messages were not told: error=%s", type(exc).__name__)
        page = read.payload
        return replace(read, complete=False, payload=replace(page, complete=False)
                       if isinstance(page, Page) else page), {}


@open_to_mcp("text", "attached", "sent_at", "sent_by")
class ClaimSource(BaseModel):
    """One visible message supporting a claim; never carries a room key or graph id."""

    text: str | None = Field(description="Null for one that was sent without words.")
    attached: list[SentWith] = Field(default=[], description="What it was sent with.")
    sent_at: datetime
    sent_by: PersonRef | None = None


@open_to_mcp(
    "id", "unit", "part", "text", "title", "summary", "attribute", "value", "state", "reasoning",
    "confidence", "asserted_at", "prediction", "since", "until", "verdict", "disputed_at", "under",
    "room", "sources")
class ClaimItem(BaseModel):
    """One external claim Nora holds about the signed-in viewer in a unit."""

    id: str
    unit: str
    part: ClaimPart
    text: str | None = None
    title: str | None = Field(None, description=(
        "What it is called, in a few words; null while it has no title."))
    summary: str | None = Field(None, description=(
        "What holds now, in a sentence or two; null while it has no summary."))
    attribute: str | None = Field(None, description=(
        "Which attribute a fact states, one word such as `home` or `status`; words may be added. "
        "Null for any other claim and while it is not said."))
    value: str | None = Field(None, description="The value of `attribute`; null without one.")
    state: ClaimState
    reasoning: ClaimReasoning | None = None
    confidence: Confidence | None = Field(None, description="How sure Nora is.")
    asserted_at: datetime
    prediction: str | None = None
    since: datetime | None = Field(None, description="When it begins to hold; null when not said.")
    until: datetime | None = Field(None, description=(
        "When it stops holding, or by when what a guess expects should have happened; null when "
        "not said."))
    verdict: ClaimVerdict | None = None
    disputed_at: datetime | None = None
    under: str | None = Field(None, description=(
        "The matter it is a part of, by its `id` in this list; null for what stands by itself."))
    room: RoomRef | None = None
    from_direct_room: bool
    sources: list[ClaimSource]


def person_ref(person: ActivePerson) -> PersonRef:
    return PersonRef(id=person.id, name=person.name)


def room_ref(room: NamedRoom | None) -> RoomRef | None:
    return RoomRef(id=room.id, name=room.name) if room is not None else None


def _to_item(shown: ShownClaim) -> ClaimItem:
    return ClaimItem(
        id=shown.id,
        unit=shown.unit,
        part=shown.part,
        text=shown.text,
        title=shown.title,
        summary=shown.summary,
        attribute=shown.attribute,
        value=shown.value,
        state=shown.state,
        reasoning=shown.reasoning,
        confidence=shown.confidence,
        asserted_at=shown.asserted_at,
        prediction=shown.prediction,
        since=shown.since,
        until=shown.until,
        verdict=shown.verdict,
        disputed_at=shown.disputed_at,
        under=shown.under,
        room=room_ref(shown.room),
        from_direct_room=shown.from_direct_room,
        sources=[
            ClaimSource(
                text=src.text,
                attached=sent_with(src.attached),
                sent_at=src.said_at,
                sent_by=person_ref(src.said_by) if src.said_by is not None else None,
            )
            for src in shown.sources
        ],
    )


def _map_page_read(read: Read[Page[T]], project: Callable[[T], ItemT]) -> Read[Page[ItemT]]:
    if read.payload is None:
        mapped_none: Read[Page[ItemT]] = replace(cast("Any", read), payload=None)
        return mapped_none
    items = tuple(project(entry) for entry in read.payload.items)
    mapped_page: Page[ItemT] = replace(cast("Any", read.payload), items=items)
    mapped: Read[Page[ItemT]] = replace(cast("Any", read), payload=mapped_page)
    return mapped


def _viewer_id(request: ReadRequest) -> str:
    person_id = request.caller.person_id
    if person_id is None:
        raise ValueError("graph claims route requires a person caller")
    return person_id


def claims_route(
    *,
    read: SubjectClaimsRead,
    bindings: BindingStore,
    viewer_access: ViewerAccess,
    screen: TextScreen,
    room_label: RoomLabel | None = None,
    primary_room: PrimaryRoom | None = None,
    clock: Callable[[], datetime] = _now_utc,
    read_timeout: float = DEFAULT_READ_TIMEOUT_SECONDS,
) -> CollectionRoute[ClaimItem]:
    """Declare the `graph` `claims` collection route for a signed-in person, and an MCP client."""
    reads = ByCaller(*(SubjectClaimReads(
        read=held,
        bindings=bindings,
        viewer_access=viewer_access,
        screen=screen,
        room_label=room_label, primary_room=primary_room,
        clock=clock,
        read_timeout=read_timeout,
    ) for held in (read, functools.partial(read, outside=True))))

    async def _list_claims(request: ReadRequest) -> Read[Page[ClaimItem]]:
        if not isinstance(request.params, ClaimListParams):
            raise TypeError("list_claims requires ClaimListParams")
        result = await reads(request.caller).list_claims(
            _viewer_id(request), unit=request.params.unit)
        return _map_page_read(result, _to_item)

    return CollectionRoute(
        contract=ContractName.GRAPH,
        collection="claims",
        stable_name="claims",
        summary="List the newest of what Nora believes about the caller in a unit.",
        item_type=ClaimItem,
        callers=PEOPLE_AND_MCP,
        list_handler=_list_claims,
        query_type=ClaimListParams,
        paged=False,
    )
