"""Route declaration for `graph` `threads` on Nora's v1 API: the matters going on in a unit."""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from typing import Annotated, Any, Literal, cast

from pydantic import AwareDatetime, BaseModel, Field, model_validator

from nora.domain.api import (
    DEFAULT_PAGE_LIMIT,
    PEOPLE_AND_MCP,
    ByCaller,
    ContractName,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
)
from nora.domain.managed_ports import BindingStore
from nora.domain.sent import SentPictures
from nora.memory.adapters.api import (
    AttachedPicture,
    ClaimListParams,
    Pictures,
    SentWith,
    _map_page_read,
    _viewer_id,
    attached_picture,
    person_ref,
    room_ref,
    sent_with,
    with_pictures,
)
from nora.memory.adapters.offers_api import OfferItem, offer_item
from nora.memory.app.api_reads import (
    DEFAULT_READ_TIMEOUT_SECONDS,
    PrimaryRoom,
    RoomLabel,
    TextScreen,
    now_utc,
)
from nora.memory.app.member_reads import OutsideGraph
from nora.memory.app.offers import OfferReads
from nora.memory.app.thread_owed import ShownOwed
from nora.memory.app.thread_places import PlaceIds, ShownPlace
from nora.memory.app.threads import (
    ClaimState,
    MemberAccess,
    MemberGraph,
    ShownClosed,
    ShownDeed,
    ShownEvent,
    ShownRow,
    ShownThread,
    ThreadKind,
    ThreadReads,
    ThreadState,
    Whose,
)
from nora.memory.domain.events import PartOfDay
from nora.memory.domain.graph_operations import Sort
from nora.memory.domain.threads import parse_address
from nora.web.v1 import CollectionRoute, PersonRef, RoomRef, open_to_mcp

log = logging.getLogger("nora.memory.threads_api")

ROOM_MAX_LENGTH = 128
THREADS_DESCRIPTION = (
    "The matters going on in a unit, as the signed-in person may see them, in the order they "
    "are owed. With `since` or `until`, only the open threads whose `event` lies in that span, "
    "in the order the events begin: `since` as now is what is coming. A thread without an "
    "event, or whose event has no time, is not among them. A plan's event is its own day, unless a "
    "step of it holds one."
)


@open_to_mcp("room", "since", "until")
class ThreadListParams(ClaimListParams):
    """Typed query parameters for `GET /v1/graph/threads`: the unit, as for claims, one of
    its rooms by the id `management` `rooms` gives it, and the span of time an event lies in."""

    room: Annotated[str, Field(
        min_length=1, max_length=ROOM_MAX_LENGTH,
        description="A shared room the caller may view. Any other, their own direct room "
                    "included, is nothing found.",
    )] | None = None
    since: AwareDatetime | None = None
    until: AwareDatetime | None = None

    @model_validator(mode="after")
    def _a_span(self) -> ThreadListParams:
        if self.since is not None and self.until is not None and self.since >= self.until:
            raise ValueError("a span ends after it begins")
        return self


@open_to_mcp(
    "id", "form", "by_nora", "room", "text", "title", "summary", "at", "by", "part", "reasoning",
    "state", "items_since", "attached")
class ThreadRow(BaseModel):
    """Something a thread comes from: what was said or sent, or what Nora believes, with who and
    when. A stretch of talk is given as its single messages."""

    id: str
    form: str | None = Field(None, description=(
        "One word for what it is: `message`, `media`, a claim's part, or `intention`; words may "
        "be added."))
    by_nora: bool = Field(False, description="Whether Nora said it herself; `by` is then null.")
    room: RoomRef | None = Field(None, description=(
        "The shared room it was said in; null when the caller may not view it now."))
    text: str | None = Field(None, description=(
        "Its words. Those said in a live call begin with that in brackets, and with whether the "
        "camera was on where it is known."))
    title: str | None = Field(None, description=(
        "What a claim is called; null without a title, and for what is no claim."))
    summary: str | None = Field(None, description="What a claim says holds now; null without one.")
    at: datetime | None = None
    by: PersonRef | None = None
    part: str | None = None
    reasoning: str | None = None
    state: ClaimState | None = None
    items_since: int | None = None
    attached: list[SentWith] = Field(default=[], description=(
        "What a message was sent with, or what a `media` row is."))


@open_to_mcp("id", "text", "people", "next_delivery_at", "thread")
class ThreadNext(BaseModel):
    """An open intention that serves the thread: what comes next."""

    id: str
    text: str | None = None
    people: list[PersonRef]
    next_delivery_at: datetime | None = None
    thread: str | None = Field(None, description=(
        "The thread it is by itself, where it can be read and stopped; null when it has none."))


@open_to_mcp(
    "id", "thread", "text", "title", "summary", "sort", "people", "at", "earlier")
class ThreadPart(BaseModel):
    """An open matter that hangs under this one, such as who is coming to a dinner. The newest
    is first."""

    id: str
    thread: str = Field(description="The thread it is by itself.")
    text: str | None = None
    title: str | None = None
    summary: str | None = None
    sort: Sort | None = Field(None, description="Null while nobody said.")
    people: list[PersonRef]
    at: datetime | None = Field(None, description="When it was last written.")
    earlier: bool = Field(description=(
        "Whether it no longer says how the matter stands: its time has passed, or a newer part "
        "of the same sort is there."))


class ThreadClosed(BaseModel):
    """A closed child: how it ended and what closed it."""

    kind: Literal["closed"] = "closed"
    id: str
    text: str | None = None
    ending: str | None = None
    ended_at: datetime | None = None
    closed_by: ThreadRow | None = None


class ThreadDeed(BaseModel):
    """A deed's account: its sentence, outcome and time; never its handoff note."""

    kind: Literal["deed"] = "deed"
    text: str | None = None
    outcome: str | None = None
    incomplete: bool
    at: datetime | None = None


class PlacePoint(BaseModel):
    lat: float
    lng: float


@open_to_mcp("name", "words")
class ThreadPlace(BaseModel):
    """A place of an event, by the name it was given."""

    id: str | None = Field(None, description=(
        "The saved place it is, as `presence` `places` names it; null when it is none, or "
        "none this person may be told of, or when that could not be read just now."))
    name: str | None = Field(None, description="Null when it cannot be told.")
    point: PlacePoint | None = Field(None, description=(
        "Where a public place is that nobody saved, as Nora found it by its name and town; null "
        "when she found none, or more than one."))
    words: str | None = Field(None, description=(
        "What to search a map for: the place and its town. Null for a saved place, and for one "
        "that no map would know."))


@open_to_mcp(
    "since", "until", "date", "part_of_day", "places", "created_by", "due", "overdue")
class ThreadEvent(BaseModel):
    """When and where it takes place, only as Nora was told: what nobody said is null. It has
    `since`, or `date` when no hour is known, or neither when only the place is. `until` beside
    `date` is the end of the last of several days."""

    since: datetime | None = Field(None, description="When it begins.")
    until: datetime | None = Field(None, description="When it ends; null when nobody said.")
    date: dt.date | None = Field(None, description="The day, when no hour is known.")
    part_of_day: PartOfDay | None = None
    places: list[ThreadPlace] = Field(
        description="Where; several while the choice is open, none when nobody said.")
    created_by: PersonRef | None = Field(None, description="The person who asked for it.")
    due: bool = Field(False, description=(
        "Whether `date` is not when it takes place but the day it has to be done by."))
    overdue: bool = Field(False, description=(
        "Whether that day has passed and it is still open."))


@open_to_mcp("by", "by_nora", "to", "to_nora")
class ThreadOwed(BaseModel):
    """Who gave their word on a matter or has to do it, and for whom. What is null and not Nora
    was not said, or cannot be told."""

    by: PersonRef | None = None
    by_nora: bool = False
    to: PersonRef | None = None
    to_nora: bool = False


@open_to_mcp(
    "id", "unit", "anchor", "room", "kind", "whose", "sort", "parts", "text", "title", "summary",
    "since", "until", "state", "reasoning", "asserted_at", "items_since", "people",
    "next_delivery_at", "next", "changed_at", "stoppable", "event", "owed", "offer")
class ThreadItem(BaseModel):
    """One matter going on in a unit, as the signed-in person may see it."""

    id: str
    unit: str
    #: The row it is about, by the id `graph` `holdings` gives it.
    anchor: str
    room: RoomRef | None = None
    kind: ThreadKind
    whose: Whose = Field(description=(
        "`people`: a matter between them. `nora`: what she promised, prepares or watches by "
        "herself."))
    sort: Sort | None = Field(None, description=(
        "Of what sort a situation is; null for an intention, and while nobody said."))
    parts: list[ThreadPart] = Field(description="The open matters that hang under it.")
    text: str | None = None
    title: str | None = Field(None, description=(
        "What a situation is called, in a few words; null while it has no title, and for an "
        "intention."))
    summary: str | None = Field(None, description=(
        "What holds now of a situation, in a sentence or two; null without one."))
    since: datetime | None = Field(None, description=(
        "When a situation begins, as Nora was told; an intention says when in its `event`."))
    until: datetime | None = Field(None, description="When a situation ends; null when not said.")
    state: ThreadState
    reasoning: str | None = None
    asserted_at: datetime | None = None
    items_since: int | None = None
    people: list[PersonRef]
    next_delivery_at: datetime | None = None
    next: list[ThreadNext]
    changed_at: datetime
    changed_by: PersonRef | None = None
    ending: str | None = None
    ended_at: datetime | None = None
    #: Whether the caller may `stop` it: it is open, and owed to them alone or an alert about them.
    stoppable: bool
    #: Whether a person's own `stop` ended it.
    stopped: bool
    event: ThreadEvent | None = None
    owed: ThreadOwed | None = Field(None, description="Null where nobody owes it to anybody.")
    #: The open offer about it or a step below it: one the caller has still to answer before any
    #: other, then the one that closes first.
    offer: OfferItem | None = None
    picture: AttachedPicture | None = Field(None, description=(
        "In a list, the newest picture or video that came with what it rests on and that the "
        "caller is shown; one thread's own answer has each under `rests_on`."))


@open_to_mcp("rests_on")
class ThreadDetail(ThreadItem):
    """A thread with what it rests on and what happened."""

    #: The newest first.
    rests_on: list[ThreadRow]
    happened: list[ThreadClosed | ThreadDeed]


def _row(row: ShownRow, found: Pictures | None = None) -> ThreadRow:
    return ThreadRow(
        id=row.id, text=row.text, title=row.title, summary=row.summary, at=row.at,
        by=person_ref(row.by) if row.by else None, form=row.form, by_nora=row.by_nora,
        room=room_ref(row.room), part=row.part, reasoning=row.reasoning, state=row.state,
        items_since=row.items_since, attached=sent_with(row.attached, found),
    )


def _place(place: ShownPlace) -> ThreadPlace:
    return ThreadPlace(
        id=place.id, name=place.name, words=place.words,
        point=PlacePoint(lat=place.point[0], lng=place.point[1]) if place.point else None)


def _event(event: ShownEvent) -> ThreadEvent:
    by = event.created_by
    return ThreadEvent(
        since=event.since, until=event.until, date=event.day, part_of_day=event.part_of_day,
        places=[_place(place) for place in event.places],
        created_by=PersonRef(id=by.id, name=by.name) if by else None,
        due=event.due, overdue=event.overdue,
    )


def _owed(owed: ShownOwed) -> ThreadOwed:
    return ThreadOwed(by=person_ref(owed.by) if owed.by else None, by_nora=owed.by_nora,
                      to=person_ref(owed.to) if owed.to else None, to_nora=owed.to_nora)


def _header(shown: ShownThread) -> dict[str, Any]:
    return {
        "id": shown.id, "unit": shown.unit, "anchor": shown.anchor,
        "room": room_ref(shown.room),
        "kind": shown.kind, "whose": shown.whose, "sort": shown.sort,
        "text": shown.text, "state": shown.state, "reasoning": shown.reasoning,
        "title": shown.title, "summary": shown.summary, "since": shown.since, "until": shown.until,
        "asserted_at": shown.asserted_at, "items_since": shown.items_since,
        "people": [person_ref(p) for p in shown.people],
        "next_delivery_at": shown.next_delivery_at, "changed_at": shown.changed_at,
        "changed_by": person_ref(shown.changed_by) if shown.changed_by else None,
        "next": [ThreadNext(id=n.id, text=n.text, people=[person_ref(p) for p in n.people],
                            next_delivery_at=n.next_delivery_at, thread=n.thread)
                 for n in shown.next],
        "parts": [ThreadPart(id=p.id, thread=p.thread, text=p.text, title=p.title,
                             summary=p.summary, sort=cast("Sort | None", p.sort),
                             people=[person_ref(one) for one in p.people], at=p.at,
                             earlier=p.earlier) for p in shown.parts],
        "ending": shown.ending, "ended_at": shown.ended_at,
        "stoppable": shown.stoppable, "stopped": shown.stopped,
        "event": _event(shown.event) if shown.event else None,
        "owed": _owed(shown.owed) if shown.owed else None,
    }


def _to_item(shown: ShownThread, found: Pictures | None = None) -> ThreadItem:
    return ThreadItem(**_header(shown), picture=next(filter(None, (
        attached_picture(thing, found) for thing in shown.pictures)), None))


def _happened(
    event: ShownClosed | ShownDeed, found: Pictures | None = None,
) -> ThreadClosed | ThreadDeed:
    if isinstance(event, ShownDeed):
        return ThreadDeed(text=event.text, outcome=event.outcome,
                          incomplete=event.incomplete, at=event.at)
    return ThreadClosed(
        id=event.id, text=event.text, ending=event.ending, ended_at=event.ended_at,
        closed_by=_row(event.closed_by, found) if event.closed_by else None,
    )


def _to_detail(shown: ShownThread, found: Pictures | None = None) -> ThreadDetail:
    return ThreadDetail(
        **_header(shown),
        rests_on=[_row(row, found) for row in shown.rests_on],
        happened=[_happened(event, found) for event in shown.happened],
    )


async def _with_offers(
    offers: OfferReads | None, viewer: str, read: Read[Any], shown: Sequence[ShownThread],
) -> tuple[Read[Any], Mapping[str, OfferItem]]:
    """The open offer of each thread by its id; the read says when it cannot tell every one."""
    if offers is None or not shown:
        return read, {}
    anchors = {address[1]: thread.id for thread in shown if (address := parse_address(thread.id))}
    try:
        found, whole = await offers.on_threads(viewer, shown[0].unit, anchors)
    except Exception as exc:  # noqa: BLE001 — fail closed; never log unit, viewer or text
        log.error("thread offers failed: error=%s", type(exc).__name__)
        return replace(read, outcome=ReadOutcome.UNAVAILABLE, payload=None, complete=False,
                       failed_sources=("graph.offers",)), {}
    if not whole:
        page = read.payload
        read = replace(read, complete=False, payload=replace(page, complete=False)
                       if isinstance(page, Page) else page)
    return read, {anchors[anchor]: offer_item(offer) for anchor, offer in found.items()}


def threads_route(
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
    offers: OfferReads | None = None,
    pictures: SentPictures | None = None,
) -> CollectionRoute[ThreadItem]:
    """Declare the `graph` `threads` collection route for a signed-in person; with `offers`, each
    thread carries its open one, and with `pictures` those its messages came with. An MCP client
    is told of no saved place and no picture, and of none of these from a private chat."""
    reads = ByCaller(*(ThreadReads(
        graph=held, bindings=bindings, viewer_access=viewer_access, screen=screen,
        room_label=room_label, primary_room=primary_room, place_ids=known, clock=clock,
        read_timeout=read_timeout,
    ) for held, known in ((graph, place_ids), (OutsideGraph(graph), None))))
    open_offers = ByCaller(offers, None if offers is None else offers.for_outside())
    shown_pictures = ByCaller(pictures, None)

    async def _list(request: ReadRequest) -> Read[Page[ThreadItem]]:
        if not isinstance(request.params, ThreadListParams):
            raise TypeError("list_threads requires ThreadListParams")
        result = await reads(request.caller).list_threads(
            _viewer_id(request), unit=request.params.unit, room=request.params.room,
            since=request.params.since, until=request.params.until, cursor=request.cursor,
            limit=request.limit or DEFAULT_PAGE_LIMIT,
        )
        result, held = await _with_offers(
            open_offers(request.caller), _viewer_id(request), result,
            result.payload.items if result.payload else ())
        pictures = shown_pictures(request.caller)
        result, found = await with_pictures(pictures, _viewer_id(request), result, (
            thing for thread in (result.payload.items if result.payload else ())
            for thing in thread.pictures))
        return _map_page_read(result, lambda thread: _to_item(thread, found).model_copy(
            update={"offer": held.get(thread.id)}))

    async def _item(request: ReadRequest) -> Read[ThreadDetail]:
        if request.item_id is None:
            raise TypeError("get_thread requires an item id")
        result = await reads(request.caller).get_thread(
            _viewer_id(request), thread_id=request.item_id)
        thread = result.payload
        result, held = await _with_offers(
            open_offers(request.caller), _viewer_id(request), result,
            (thread,) if thread is not None else ())
        if thread is None or result.payload is None:
            return cast("Read[ThreadDetail]", replace(cast("Any", result), payload=None))
        pictures = shown_pictures(request.caller)
        result, found = await with_pictures(pictures, _viewer_id(request), result, (
            thing for row in thread.rests_on for thing in row.attached))
        return cast("Read[ThreadDetail]", replace(cast("Any", result), payload=_to_detail(
            thread, found).model_copy(update={"offer": held.get(thread.id)})))

    return CollectionRoute(
        contract=ContractName.GRAPH,
        collection="threads",
        stable_name="threads",
        summary="List the matters going on in a unit.",
        item_type=ThreadItem,
        callers=PEOPLE_AND_MCP,
        list_handler=_list,
        item_handler=_item,
        detail_type=ThreadDetail,
        query_type=ThreadListParams,
        description=THREADS_DESCRIPTION,
        paged=True,
    )
