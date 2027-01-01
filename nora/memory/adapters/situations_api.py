"""Route declaration for `graph` `situations` on Nora's v1 API: what is going on in a unit and has
not ended, listed without the quiet ones, or asked for by words or by what it is about."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import Annotated, Any, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from nora.domain.api import (
    DEFAULT_PAGE_LIMIT,
    PEOPLE_AND_MCP,
    ByCaller,
    ContractName,
    Page,
    Read,
    ReadRequest,
)
from nora.domain.managed_ports import BindingStore
from nora.memory.adapters.api import (
    ClaimListParams,
    _map_page_read,
    _viewer_id,
    person_ref,
    room_ref,
)
from nora.memory.adapters.threads_api import ROOM_MAX_LENGTH, ThreadOwed, ThreadPlace, _owed, _place
from nora.memory.app.api_reads import (
    DEFAULT_READ_TIMEOUT_SECONDS,
    PrimaryRoom,
    RoomLabel,
    TextScreen,
    now_utc,
)
from nora.memory.app.member_reads import MemberAccess, MemberGraph, OutsideGraph
from nora.memory.app.situations import ShownSituation, SituationReads
from nora.memory.app.thread_places import PlaceIds
from nora.memory.domain.events import PartOfDay
from nora.memory.domain.graph import Confidence
from nora.memory.domain.graph_operations import Sort
from nora.memory.domain.situations import SituationsAsked
from nora.web.v1 import CollectionRoute, PersonRef, RoomRef, open_to_mcp

WORDS_MAX_LENGTH = 2000
ID_MAX_LENGTH = 128
SITUATIONS_DESCRIPTION = (
    "The situations of a unit that have not ended, as the signed-in person may see them, the one "
    "last told of first: plans, questions, what goes on and what was noticed. The list leaves out "
    "the quiet ones, of which nobody has said anything for a month; a query by `words` or `about` "
    "finds those too and says so in `quiet`, the best match first. Each has the id it has in "
    "`holdings`."
)


@open_to_mcp("room")
class SituationListParams(ClaimListParams):
    """Typed query parameters for `GET /v1/graph/situations`: the unit, as for claims, and one of
    its rooms by the id `graph` `rooms` gives it."""

    room: Annotated[str, Field(
        min_length=1, max_length=ROOM_MAX_LENGTH,
        description="A shared room the caller may view. Any other, their own direct room "
                    "included, is nothing found.",
    )] | None = None


@open_to_mcp("words", "about")
class SituationQuery(ClaimListParams):
    """Typed search filter for `POST /v1/graph/queries` (`collection='situations'`): `words`,
    `about`, or both, in one unit."""

    model_config = ConfigDict(strict=True)

    words: Annotated[str, Field(
        min_length=1, max_length=WORDS_MAX_LENGTH,
        description="Words of what is looked for. A rare word counts more than a common one.",
    )] | None = None
    about: Annotated[str, Field(
        min_length=1, max_length=ID_MAX_LENGTH,
        description="Whom or what it is about: the id of a person, as `people` gives it, or of a "
                    "thing, as `about` does.",
    )] | None = None

    @field_validator("words", "about")
    @classmethod
    def _says_something(cls, value: str | None) -> str | None:
        if value is not None and (not value.strip() or "\x00" in value):
            raise ValueError("must not be blank or hold a character no stored text can hold")
        return value

    @model_validator(mode="after")
    def _asks(self) -> SituationQuery:
        if self.words is None and self.about is None:
            raise ValueError("words, about or both")
        return self


@open_to_mcp("id", "text")
class SituationIntention(BaseModel):
    """An open intention of Nora's that rests on the situation, by its id in `holdings`."""

    id: str
    text: str | None = None


@open_to_mcp(
    "id", "unit", "text", "title", "summary", "sort", "at", "since", "until", "part_of_day",
    "due", "places", "owed", "people", "about", "room", "confidence", "reasoning", "intentions",
    "evidence", "quiet")
class SituationItem(BaseModel):
    """A situation of a unit that has not ended, as the signed-in person may see it."""

    id: str = Field(description="The id it has in `holdings`, where its sources are.")
    unit: str
    text: str | None = Field(None, description=(
        "Nora's own sentence on it; null when it cannot be told."))
    title: str | None = Field(None, description="What it is called; null without a title.")
    summary: str | None = Field(None, description=(
        "What holds now and what is still open; null without one."))
    sort: Sort | None = Field(None, description="What it asks of people; null while nobody said.")
    at: datetime | None = Field(None, description="When it was last told of.")
    since: datetime | None = Field(None, description=(
        "When it begins, as Nora was told; null when not said."))
    until: datetime | None = Field(None, description="When it ends; null when not said.")
    part_of_day: PartOfDay | None = Field(None, description=(
        "The part of that day, where that much is known and no hour is."))
    due: dt.date | None = Field(None, description=(
        "The day it has to be done by, which is not when it takes place."))
    places: list[ThreadPlace] = Field(description=(
        "Where it takes place; several while the choice is open, none when nobody said."))
    owed: ThreadOwed | None = Field(None, description="Null where nobody owes it to anybody.")
    people: list[PersonRef] = Field(description="Whom it is about.")
    about: list[str] = Field(description=(
        "The things it is about, such as a place or a project, by their ids."))
    room: RoomRef | None = Field(None, description=(
        "The shared room it was told in; null when the caller may not view it now, and where it "
        "is of no one room."))
    confidence: Confidence | None = Field(None, description="How sure Nora is.")
    reasoning: str | None = None
    intentions: list[SituationIntention]
    evidence: list[str] = Field(description=(
        "The rows it cites that the caller may see, by their ids in `holdings`."))
    quiet: bool = Field(description=(
        "Whether it has left the list, because a month passed since the last word about it, its "
        "day and the day it was due."))


def _to_item(shown: ShownSituation) -> SituationItem:
    return SituationItem(
        id=shown.id, unit=shown.unit, text=shown.text, title=shown.title, summary=shown.summary,
        sort=cast("Sort | None", shown.sort), at=shown.at, since=shown.since, until=shown.until,
        part_of_day=shown.part_of_day, due=shown.due,
        places=[_place(place) for place in shown.places],
        owed=_owed(shown.owed) if shown.owed else None,
        people=[person_ref(person) for person in shown.people], about=list(shown.about),
        room=room_ref(shown.room), confidence=shown.confidence, reasoning=shown.reasoning,
        intentions=[SituationIntention(id=one.id, text=one.text) for one in shown.intentions],
        evidence=list(shown.evidence), quiet=shown.quiet)


def situations_route(
    *,
    graph: MemberGraph,
    bindings: BindingStore,
    viewer_access: MemberAccess,
    screen: TextScreen,
    room_label: RoomLabel | None = None,
    primary_room: PrimaryRoom | None = None,
    place_ids: PlaceIds | None = None,
    clock: Callable[[], datetime] = now_utc,
    read_timeout: float = DEFAULT_READ_TIMEOUT_SECONDS,
) -> CollectionRoute[SituationItem]:
    """Declare the `graph` `situations` collection route for a signed-in person, and for an MCP
    client, whose reads are narrowed to what may leave Nora before anything is looked for and who
    is told of no saved place."""
    readers = ByCaller(*(SituationReads(
        graph=held, bindings=bindings, viewer_access=viewer_access, screen=screen,
        room_label=room_label, primary_room=primary_room, place_ids=known, clock=clock,
        read_timeout=read_timeout,
    ) for held, known in ((graph, place_ids), (OutsideGraph(graph), None))))

    async def _page(
        request: ReadRequest, unit: str, asked: SituationsAsked,
    ) -> Read[Page[SituationItem]]:
        return _map_page_read(await readers(request.caller).list_situations(
            _viewer_id(request), unit=unit, asked=asked, cursor=request.cursor,
            limit=request.limit or DEFAULT_PAGE_LIMIT), _to_item)

    async def _list(request: ReadRequest) -> Read[Page[SituationItem]]:
        params = request.params
        if not isinstance(params, SituationListParams):
            raise TypeError("list_situations requires SituationListParams")
        return await _page(request, params.unit, SituationsAsked(room=params.room))

    async def _query(request: ReadRequest) -> Read[Page[SituationItem]]:
        params = request.params
        if not isinstance(params, SituationQuery):
            raise TypeError("query_situations requires SituationQuery")
        return await _page(request, params.unit, SituationsAsked(
            words=params.words, about=params.about, quiet=True))

    async def _item(request: ReadRequest) -> Read[SituationItem]:
        if request.item_id is None:
            raise TypeError("get_situation requires an item id")
        result = await readers(request.caller).get_situation(
            _viewer_id(request), situation_id=request.item_id)
        payload = None if result.payload is None else _to_item(result.payload)
        return cast("Read[SituationItem]", replace(cast("Any", result), payload=payload))

    return CollectionRoute(
        contract=ContractName.GRAPH, collection="situations", stable_name="situations",
        summary="List the situations of a unit that have not ended.",
        item_type=SituationItem, callers=PEOPLE_AND_MCP, list_handler=_list, item_handler=_item,
        query_type=SituationListParams, query_body_type=SituationQuery, query_handler=_query,
        paged=True, description=SITUATIONS_DESCRIPTION)
