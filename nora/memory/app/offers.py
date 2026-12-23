"""Read use case for `GET /v1/graph/offers/{id}`: an offer for whoever may see the matter it is
about, computed from the rows the member authority admits and from nothing else."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from nora.domain.api import MAX_PAGE_LIMIT, Page, Read
from nora.domain.identity import room_handle
from nora.domain.lineage import split_room
from nora.domain.managed_ports import BindingStore
from nora.memory.app.api_reads import (
    DEFAULT_READ_TIMEOUT_SECONDS,
    ActivePerson,
    NotVisible,
    ReleaseGuard,
    RoomKey,
    RoomLabel,
    TextScreen,
    Unsettled,
    now_utc,
)
from nora.memory.app.member_reads import MemberAccess, MemberGraph, read_twice
from nora.memory.domain.conditions import Predicate, decode_condition
from nora.memory.domain.query_engine import GraphReadBudget, GraphRow
from nora.memory.domain.query_engine import MemberGraphRead as MemberRead
from nora.memory.domain.threads import is_open_intention, parse_address, thread_address

_SOURCE = "graph.offers"
_ORDER = "until,id"
#: The most waiting intentions one list looks at.
CANDIDATES = 100
OFFER_BUDGET = GraphReadBudget(
    anchors=4, candidates=4, revision_hops=8, edges=8, rows=2 * CANDIDATES, seconds=5.0)


#: Whether a person may speak in a room now; raises when it cannot be told.
MaySpeak = Callable[[str, RoomKey], Awaitable[bool]]
OfferState = Literal["open", "closed", "replaced"]


class OfferHolders(Protocol):
    """The intentions that wait for an offer's answer, by the graph ids of both."""

    async def holder(self, unit: str, offer: str) -> str | None: ...

    async def waiting(
        self, unit: str, limit: int, *, intentions: Collection[str] | None = None,
    ) -> tuple[tuple[str, str], ...]:
        """The offer and the intention of each open one, or of those of `intentions`, newest
        first."""


@dataclass(frozen=True)
class ShownOption:
    id: str
    label: str | None
    picked_by: tuple[ActivePerson, ...]


@dataclass(frozen=True)
class ShownOffer:
    """An offer as its viewer may see it. What the pick needs beside it is never sent."""

    id: str
    intention: str
    question: str | None
    options: tuple[ShownOption, ...]
    people: tuple[ActivePerson, ...]
    room: tuple[str, str | None]
    kind: str
    state: OfferState
    replaced_by: str | None
    until: datetime | None
    can_pick: bool
    mine: str | None
    unit: str
    graph_id: str
    place: RoomKey
    #: The ids it was put to that are the viewer's; none when it was not put to them.
    asked_as: tuple[str, ...]


def offer_body(row: GraphRow) -> Mapping[str, Any] | None:
    """The folded offer a row holds, or None for a row that is not one."""
    image = row.image or {}
    if row.source != "platform_object_state" or image.get("source_kind") != "offer":
        return None
    state = image.get("source_state")
    return state if isinstance(state, Mapping) else None


@dataclass(frozen=True)
class _Found:
    """An offer as the snapshot saw it, before the names of its people are looked up."""

    head: GraphRow
    holder: GraphRow
    body: Mapping[str, Any]
    place: RoomKey
    mine: frozenset[str]
    #: The offer that took this one's place, by its graph id.
    replaced_by: str | None = None


async def _admitted(read: MemberRead, pairs: Iterable[tuple[str, str]]) -> list[_Found]:
    """Those of `pairs` whose offer and intention the viewer may both see."""
    pairs = tuple(pairs)
    if not pairs:
        return []
    opened = await read.open_rows(tuple(dict.fromkeys(i for pair in pairs for i in pair)))
    if opened.status in ("unavailable", "partial"):
        raise Unsettled
    rows = {row.graph_id: row for row in opened.values}
    found = []
    for offer, intention in pairs:
        head, holder = rows.get(offer), rows.get(intention)
        body = offer_body(head) if head is not None else None
        if head is None or holder is None or body is None:
            continue
        platform, conversation = split_room(head.origin_room or "")
        if platform is None or (platform, conversation) not in read.snapshot.rooms:
            continue
        found.append(_Found(
            head, holder, body, (platform, conversation), read.scope.viewer_ids,
            await _successor(read, holder, offer) if holder.state == "superseded" else None))
    return found


async def _successor(read: MemberRead, holder: GraphRow, offer: str) -> str | None:
    """The offer the holder's current revision waits for, when the viewer may see it."""
    current = await read.current((holder.graph_id,))
    if current.status in ("unavailable", "partial"):
        raise Unsettled
    opened = await read.open_rows(tuple(row.graph_id for _, row in current.values))
    if opened.status in ("unavailable", "partial"):
        raise Unsettled
    for row in opened.values:
        image = row.image or {}
        condition = decode_condition(str(image.get("done_when_form")), image.get("done_when"))
        if isinstance(condition, Predicate) and condition.graph_id != offer:
            return condition.graph_id
    return None


def closes_first(offer: ShownOffer) -> tuple[bool, datetime, str]:
    """The order of offers: the one that closes first, one with no such time after the others."""
    return offer.until is None, offer.until or datetime.min.replace(tzinfo=UTC), offer.id


class OfferReads:
    def __init__(
        self, *, graph: MemberGraph, bindings: BindingStore, viewer_access: MemberAccess,
        screen: TextScreen, holders: OfferHolders, may_speak: MaySpeak,
        room_label: RoomLabel | None = None,
        clock: Callable[[], datetime] = now_utc,
        read_timeout: float = DEFAULT_READ_TIMEOUT_SECONDS,
    ) -> None:
        self._graph = graph
        self._viewer_access = viewer_access
        self._holders = holders
        self._may_speak = may_speak
        self._room_label = room_label
        self._timeout = read_timeout
        self._guard = ReleaseGuard(source=_SOURCE, bindings=bindings, screen=screen, clock=clock)

    async def _read(
        self, viewer: str, unit: str, pairs: Iterable[tuple[str, str]],
    ) -> tuple[ShownOffer, ...]:
        found, people = await read_twice(
            self._graph, self._guard, self._viewer_access, self._timeout, OFFER_BUDGET,
            viewer, unit, lambda read: _admitted(read, pairs),
            lambda offers: (name for offer in offers for name in _named(offer.body)))
        shown = [self._render(unit, offer, people) for offer in found]
        # Whether they may answer is asked once for a room, and only where they were asked.
        rooms = {offer.place for offer in shown if offer.can_pick}
        speaks = {room for room in rooms if await self._may_speak(viewer, room)}
        return tuple(replace(offer, can_pick=offer.can_pick and offer.place in speaks)
                     for offer in shown)

    async def open_for(
        self, viewer: str, unit: str, intentions: Collection[str],
    ) -> Mapping[str, ShownOffer]:
        """The open offers those intentions wait for, by intention; raises when not to be told."""
        waiting = await self._holders.waiting(unit, CANDIDATES, intentions=intentions)
        if not waiting:
            return {}
        return {offer.intention: offer for offer in await self._read(viewer, unit, waiting)
                if offer.state == "open"}

    async def list_offers(
        self, viewer: str, *, unit: str, limit: int = MAX_PAGE_LIMIT,
    ) -> Read[Page[ShownOffer]]:
        """The open offers of a unit the viewer may see, the one that closes first before others."""
        async def _answer() -> Page[ShownOffer]:
            waiting = await self._holders.waiting(unit, CANDIDATES + 1)
            shown = sorted((offer for offer in await self._read(viewer, unit, waiting[:CANDIDATES])
                            if offer.state == "open"), key=closes_first)
            return Page(items=tuple(shown[:limit]), order=_ORDER, next_cursor=None,
                        complete=len(shown) <= limit and len(waiting) <= CANDIDATES)

        return await self._guard.answer(_answer)

    async def get_offer(self, viewer: str, *, offer_id: str) -> Read[ShownOffer]:
        """One offer, or nothing found: an offer whose matter the viewer may not see, one that is
        gone and one that never was answer the same."""
        async def _answer() -> ShownOffer:
            address = parse_address(offer_id)
            holder = None if address is None else await self._holders.holder(*address)
            if address is None or holder is None:
                raise NotVisible
            shown = await self._read(viewer, address[0], ((address[1], holder),))
            if not shown:
                raise NotVisible
            return shown[0]

        return await self._guard.answer(_answer)

    def _render(
        self, unit: str, found: _Found, people: Mapping[str, ActivePerson],
    ) -> ShownOffer:
        body, head = found.body, found.head
        picks = body["picks"]
        closes = body["close_ms"]
        until = None if closes is None else datetime.fromtimestamp(closes / 1000, UTC)
        waits = is_open_intention(found.holder) and (
            until is None or self._guard.read_clock() < until)
        state: OfferState = ("open" if waits else "closed" if found.replaced_by is None
                             else "replaced")
        asked_as = tuple(person for person in body["asked"] if person in found.mine)
        label = self._room_label(*found.place) if self._room_label else None
        return ShownOffer(
            id=thread_address(unit, head.graph_id), intention=found.holder.graph_id, unit=unit,
            graph_id=head.graph_id, place=found.place,
            question=self._guard.safe_text(body["question"]),
            options=tuple(ShownOption(
                option["ref"], self._guard.safe_text(option["label"]), _people(
                    (pick["by"] for pick in picks.values() if pick["option"] == option["ref"]),
                    people)) for option in body["options"]),
            people=_people(body["asked"], people),
            room=(room_handle(head.origin_room or ""),
                  self._guard.safe_text(label) if label else None),
            kind=body["offer"], state=state, until=until, asked_as=asked_as,
            replaced_by=(None if found.replaced_by is None
                         else thread_address(unit, found.replaced_by)),
            can_pick=state == "open" and bool(asked_as),
            mine=next((picks[person]["option"] for person in asked_as if person in picks), None))


def _named(body: Mapping[str, Any]) -> Iterable[str]:
    return (*body.get("asked", ()), *(pick["by"] for pick in body.get("picks", {}).values()))


def _people(ids: Iterable[str], people: Mapping[str, ActivePerson]) -> tuple[ActivePerson, ...]:
    return tuple({people[i].id: people[i] for i in ids if i in people}.values())
