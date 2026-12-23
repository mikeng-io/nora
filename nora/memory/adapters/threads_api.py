"""Route declaration for `graph` `threads` on Nora's v1 API: the matters going on in a unit."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any, Literal, cast

from pydantic import BaseModel

from nora.domain.api import (
    DEFAULT_PAGE_LIMIT,
    CallerKind,
    ContractName,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
)
from nora.domain.managed_ports import BindingStore
from nora.memory.adapters.api import ClaimListParams, _map_page_read, _viewer_id
from nora.memory.adapters.offers_api import OfferItem, offer_item
from nora.memory.app.api_reads import (
    DEFAULT_READ_TIMEOUT_SECONDS,
    ActivePerson,
    RoomLabel,
    TextScreen,
    now_utc,
)
from nora.memory.app.offers import OfferReads, closes_first
from nora.memory.app.threads import (
    ClaimState,
    MemberAccess,
    MemberGraph,
    ShownClosed,
    ShownDeed,
    ShownRow,
    ShownThread,
    ThreadKind,
    ThreadReads,
    ThreadState,
)
from nora.memory.domain.threads import parse_address
from nora.web.v1 import CollectionRoute

log = logging.getLogger("nora.memory.threads_api")


class ThreadListParams(ClaimListParams):
    """Typed query parameters for `GET /v1/graph/threads`: the unit, as for claims."""


class ThreadPerson(BaseModel):
    """An active person in a thread."""

    id: str
    name: str


class ThreadRow(BaseModel):
    """A row a thread rests on: what was said, seen or counted, with who and when."""

    id: str
    text: str | None = None
    at: datetime | None = None
    by: ThreadPerson | None = None
    part: str | None = None
    reasoning: str | None = None
    state: ClaimState | None = None
    items_since: int | None = None


class ThreadNext(BaseModel):
    """An open intention that serves the thread: what comes next."""

    id: str
    text: str | None = None
    people: list[ThreadPerson]
    next_delivery_at: datetime | None = None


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


class ThreadItem(BaseModel):
    """One matter going on in a unit, as the signed-in person may see it."""

    id: str
    unit: str
    room: str | None = None
    kind: ThreadKind
    text: str | None = None
    state: ThreadState
    reasoning: str | None = None
    asserted_at: datetime | None = None
    items_since: int | None = None
    people: list[ThreadPerson]
    next_delivery_at: datetime | None = None
    next: list[ThreadNext]
    changed_at: datetime
    ending: str | None = None
    ended_at: datetime | None = None
    #: The open offer it or one of its next steps waits for: one the caller has still to answer
    #: before any other, then the one that closes first.
    offer: OfferItem | None = None


class ThreadDetail(ThreadItem):
    """A thread with what it rests on and what happened."""

    rests_on: list[ThreadRow]
    happened: list[ThreadClosed | ThreadDeed]


def _person(person: ActivePerson) -> ThreadPerson:
    return ThreadPerson(id=person.id, name=person.name)


def _row(row: ShownRow) -> ThreadRow:
    return ThreadRow(
        id=row.id, text=row.text, at=row.at, by=_person(row.by) if row.by else None, part=row.part,
        reasoning=row.reasoning, state=row.state, items_since=row.items_since,
    )


def _header(shown: ShownThread) -> dict[str, Any]:
    return {
        "id": shown.id, "unit": shown.unit, "room": shown.room, "kind": shown.kind,
        "text": shown.text, "state": shown.state, "reasoning": shown.reasoning,
        "asserted_at": shown.asserted_at, "items_since": shown.items_since,
        "people": [_person(p) for p in shown.people],
        "next_delivery_at": shown.next_delivery_at, "changed_at": shown.changed_at,
        "next": [ThreadNext(id=n.id, text=n.text, people=[_person(p) for p in n.people],
                            next_delivery_at=n.next_delivery_at) for n in shown.next],
        "ending": shown.ending, "ended_at": shown.ended_at,
    }


def _to_item(shown: ShownThread) -> ThreadItem:
    return ThreadItem(**_header(shown))


def _happened(event: ShownClosed | ShownDeed) -> ThreadClosed | ThreadDeed:
    if isinstance(event, ShownDeed):
        return ThreadDeed(text=event.text, outcome=event.outcome,
                          incomplete=event.incomplete, at=event.at)
    return ThreadClosed(
        id=event.id, text=event.text, ending=event.ending, ended_at=event.ended_at,
        closed_by=_row(event.closed_by) if event.closed_by else None,
    )


def _to_detail(shown: ShownThread) -> ThreadDetail:
    return ThreadDetail(
        **_header(shown),
        rests_on=[_row(row) for row in shown.rests_on],
        happened=[_happened(event) for event in shown.happened],
    )


def _waiting(thread: ShownThread) -> frozenset[str]:
    """The intentions an offer on this thread could wait in: its anchor and its next steps."""
    address = parse_address(thread.id)
    return frozenset({*((address[1],) if address else ()), *(step.id for step in thread.next)})


async def _with_offers(
    offers: OfferReads | None, viewer: str, read: Read[Any], shown: Sequence[ShownThread],
) -> tuple[Read[Any], Mapping[str, OfferItem]]:
    """The open offer of each thread by its id; a read that cannot tell them is unavailable."""
    if offers is None or not shown:
        return read, {}
    wanted = {thread.id: _waiting(thread) for thread in shown}
    try:
        found = await offers.open_for(
            viewer, shown[0].unit, frozenset[str]().union(*wanted.values()))
    except Exception as exc:  # noqa: BLE001 — fail closed; never log unit, viewer or text
        log.error("thread offers failed: error=%s", type(exc).__name__)
        return replace(read, outcome=ReadOutcome.UNAVAILABLE, payload=None, complete=False,
                       failed_sources=("graph.offers",)), {}
    mine = {thread: [found[key] for key in keys if key in found]
            for thread, keys in wanted.items()}
    return read, {thread: offer_item(min(held, key=lambda offer: (
        not offer.can_pick or offer.mine is not None, *closes_first(offer))))
        for thread, held in mine.items() if held}


def threads_route(
    *,
    graph: MemberGraph,
    bindings: BindingStore,
    viewer_access: MemberAccess,
    screen: TextScreen,
    room_label: RoomLabel | None = None,
    clock: Callable[[], datetime] = now_utc,
    read_timeout: float = DEFAULT_READ_TIMEOUT_SECONDS,
    offers: OfferReads | None = None,
) -> CollectionRoute[ThreadItem]:
    """Declare the `graph` `threads` collection route for a signed-in person; with `offers`, each
    thread carries its open one."""
    reads = ThreadReads(
        graph=graph, bindings=bindings, viewer_access=viewer_access, screen=screen,
        room_label=room_label, clock=clock, read_timeout=read_timeout,
    )

    async def _list(request: ReadRequest) -> Read[Page[ThreadItem]]:
        if not isinstance(request.params, ThreadListParams):
            raise TypeError("list_threads requires ThreadListParams")
        result = await reads.list_threads(
            _viewer_id(request), unit=request.params.unit, cursor=request.cursor,
            limit=request.limit or DEFAULT_PAGE_LIMIT,
        )
        result, held = await _with_offers(
            offers, _viewer_id(request), result, result.payload.items if result.payload else ())
        return _map_page_read(result, lambda thread: _to_item(thread).model_copy(
            update={"offer": held.get(thread.id)}))

    async def _item(request: ReadRequest) -> Read[ThreadDetail]:
        if request.item_id is None:
            raise TypeError("get_thread requires an item id")
        result = await reads.get_thread(_viewer_id(request), thread_id=request.item_id)
        thread = result.payload
        result, held = await _with_offers(
            offers, _viewer_id(request), result, (thread,) if thread is not None else ())
        if thread is None or result.payload is None:
            return cast("Read[ThreadDetail]", replace(cast("Any", result), payload=None))
        return cast("Read[ThreadDetail]", replace(cast("Any", result), payload=_to_detail(
            thread).model_copy(update={"offer": held.get(thread.id)})))

    return CollectionRoute(
        contract=ContractName.GRAPH,
        collection="threads",
        stable_name="threads",
        item_type=ThreadItem,
        callers=frozenset({CallerKind.PERSON}),
        list_handler=_list,
        item_handler=_item,
        detail_type=ThreadDetail,
        query_type=ThreadListParams,
        paged=True,
    )
