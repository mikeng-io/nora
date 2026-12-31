"""Read use cases for `graph` `offers`: an offer for whoever may see the matter it is about,
computed from the rows the member authority admits and from nothing else."""

from __future__ import annotations

import copy
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Literal, Protocol, TypeVar

from nora.domain.api import (
    MAX_PAGE_LIMIT,
    InvalidCursorError,
    NamedRoom,
    Page,
    Read,
    decode_cursor,
    encode_cursor,
)
from nora.domain.lineage import split_room
from nora.domain.managed_ports import BindingStore
from nora.memory.app.api_reads import (
    DEFAULT_READ_TIMEOUT_SECONDS,
    ActivePerson,
    NotVisible,
    PrimaryRoom,
    ReleaseGuard,
    RoomKey,
    RoomLabel,
    TextScreen,
    Unsettled,
    now_utc,
)
from nora.memory.app.member_reads import MemberAccess, MemberGraph, OutsideGraph, read_twice
from nora.memory.domain.conditions import Predicate, decode_condition
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadResult, GraphRow
from nora.memory.domain.query_engine import MemberGraphRead as MemberRead
from nora.memory.domain.threads import is_open, is_open_intention
from nora.memory.domain.time_trigger import aware_instant

_SOURCE = "graph.offers"
_ORDER = "until,id"
#: What one step of a read may reach, with room for both ends of each link. A read takes as many
#: steps as it needs.
OFFER_BUDGET = GraphReadBudget(
    anchors=200, candidates=200, revision_hops=8, edges=400, rows=200, seconds=5.0)
#: Offers opened in one step, each with the intention that waits for it.
_OPENED = 100
#: Intentions climbed from in one step, which leaves each room for its links.
_CLIMBED = 50

T = TypeVar("T")
#: Whether a person may speak in a room now; raises when it cannot be told.
MaySpeak = Callable[[str, RoomKey], Awaitable[bool]]
OfferState = Literal["open", "closed", "replaced"]


@dataclass(frozen=True)
class WaitingOffer:
    """An offer and the open intention that waits for its answer, by their graph ids."""

    offer: str
    intention: str
    until: datetime | None = None


class OfferHolders(Protocol):
    """The intentions that wait for an offer's answer."""

    async def holder(self, offer: str) -> tuple[str, str] | None:
        """The unit of an offer, and the intention that waits for it or was the last to."""

    async def waiting(self, unit: str) -> tuple[WaitingOffer, ...]:
        """Every offer an open intention of the unit waits for."""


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
    room: NamedRoom
    kind: str
    state: OfferState
    replacement: str | None
    until: datetime | None
    can_pick: bool
    mine: str | None
    unit: str
    place: RoomKey
    #: The ids it was put to that are the viewer's; none when it was not put to them.
    asked_as: tuple[str, ...]
    #: The anchors of the threads it stands on, where a read looked for them.
    matters: frozenset[str] = frozenset()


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
    replacement: str | None = None
    matters: frozenset[str] = frozenset()

    @property
    def until(self) -> datetime | None:
        closes = self.body["close_ms"]
        return None if closes is None else datetime.fromtimestamp(closes / 1000, UTC)

    def is_open(self, now: datetime) -> bool:
        return is_open_intention(self.holder) and (self.until is None or now < self.until)


def _whole(result: GraphReadResult[T]) -> tuple[T, ...]:
    """What a step reached; one that failed or was stopped leaves the read unsettled."""
    if result.status != "ok":
        raise Unsettled
    return result.values


def _steps(items: Sequence[T], size: int) -> Iterable[Sequence[T]]:
    return (items[start:start + size] for start in range(0, len(items), size))


async def _admitted(read: MemberRead, waiting: Sequence[WaitingOffer]) -> list[_Found]:
    """Those offers of one step whose head and intention the viewer may both see."""
    ids = tuple(dict.fromkeys(i for pair in waiting for i in (pair.offer, pair.intention)))
    rows = {row.graph_id: row for row in _whole(await read.open_rows(ids))}
    found = []
    for pair in waiting:
        head, holder = rows.get(pair.offer), rows.get(pair.intention)
        body = offer_body(head) if head is not None else None
        if head is None or holder is None or body is None:
            continue
        platform, conversation = split_room(head.origin_room or "")
        if platform is None:
            continue
        found.append(_Found(
            head, holder, body, (platform, conversation), read.scope.viewer_ids,
            await _replacement(read, holder, pair.offer) if holder.state == "superseded"
            else None))
    return found


async def _replacement(read: MemberRead, holder: GraphRow, offer: str) -> str | None:
    """The offer the holder's current revision waits for, when the viewer may see it."""
    current = _whole(await read.current((holder.graph_id,)))
    for row in _whole(await read.open_rows(tuple(row.graph_id for _, row in current))):
        image = row.image or {}
        condition = decode_condition(str(image.get("done_when_form")), image.get("done_when"))
        if isinstance(condition, Predicate) and condition.graph_id != offer:
            return condition.graph_id
    return None


async def _served(
    read: MemberRead, steps: Sequence[str],
) -> tuple[dict[str, list[str]], bool]:
    """The open rows each of these serves or rests on, as they are now, and whether all."""
    served: dict[str, list[str]] = {}
    whole = True
    for part in _steps(steps, _CLIMBED):
        edges, _ = await read.edge_batch(tuple(part), ("serves", "rests_on"))
        whole = whole and edges.status != "partial"
        links = [(row.edge.source, row.edge.target)
                 for row in (edges.values if edges.status == "partial" else _whole(edges))
                 if row.edge is not None and row.edge.source in part]
        current = dict(_whole(await read.current(tuple(dict.fromkeys(t for _, t in links)))))
        for source, target in links:
            if (row := current.get(target)) is not None and is_open(row):
                served.setdefault(source, []).append(row.graph_id)
    return served, whole


async def _matters(
    read: MemberRead, intentions: Iterable[str], anchors: Collection[str],
) -> tuple[dict[str, frozenset[str]], bool]:
    """Which of `anchors` each intention is or leads to, at any depth, and whether that is all."""
    whole = True
    found: dict[str, set[str]] = {key: set() for key in intentions}
    reached = {(key, key) for key in found}
    rising = {key: {key} for key in found}
    while rising:
        for step in rising.keys() & set(anchors):
            for start in rising.pop(step):
                found[start].add(step)
        served, every = await _served(read, tuple(rising))
        whole = whole and every
        above: dict[str, set[str]] = {}
        for step, starts in rising.items():
            for parent in served.get(step, ()):
                if fresh := {start for start in starts if (start, parent) not in reached}:
                    reached.update((start, parent) for start in fresh)
                    above.setdefault(parent, set()).update(fresh)
        rising = above
    return {key: frozenset(matters) for key, matters in found.items()}, whole


#: The order of offers: the one that closes first, one with no such time after the others.
_Place = tuple[bool, datetime, str]


def _place(until: datetime | None, offer: str) -> _Place:
    return until is None, until or datetime.min.replace(tzinfo=UTC), offer


def _cursor(offer: ShownOffer) -> str:
    return encode_cursor({"u": offer.until.isoformat() if offer.until else None, "o": offer.id})


def _from_cursor(token: str) -> _Place:
    data = decode_cursor(token)
    until, offer = data.get("u"), data.get("o")
    if set(data) != {"u", "o"} or not isinstance(offer, str) or (
            until is not None and aware_instant(until) is None):
        raise InvalidCursorError("invalid cursor")
    return _place(aware_instant(until), offer)


class OfferReads:
    def __init__(
        self, *, graph: MemberGraph, bindings: BindingStore, viewer_access: MemberAccess,
        screen: TextScreen, holders: OfferHolders, may_speak: MaySpeak, taken: bool,
        room_label: RoomLabel | None = None, primary_room: PrimaryRoom | None = None,
        clock: Callable[[], datetime] = now_utc,
        read_timeout: float = DEFAULT_READ_TIMEOUT_SECONDS,
    ) -> None:
        self._graph = graph
        self._viewer_access = viewer_access
        self._holders = holders
        self._may_speak = may_speak
        # Whether picks are taken here: while they are not, no thread carries an offer.
        self._taken = taken
        self._room_label = room_label
        self._primary_room = primary_room
        self._timeout = read_timeout
        self._guard = ReleaseGuard(source=_SOURCE, bindings=bindings, screen=screen, clock=clock)

    def for_outside(self) -> OfferReads:
        """The same offers for an MCP client: those alone that may leave Nora."""
        narrowed = copy.copy(self)
        narrowed._graph = OutsideGraph(self._graph)
        return narrowed

    async def _read(
        self, viewer: str, unit: str, now: datetime,
        work: Callable[[MemberRead], Awaitable[Sequence[_Found]]],
    ) -> tuple[ShownOffer, ...]:
        found, people = await read_twice(
            self._graph, self._guard, self._viewer_access, self._timeout, OFFER_BUDGET,
            viewer, unit, work,
            lambda offers: (name for offer in offers for name in _named(offer.body)))
        shown = [self._render(unit, offer, people, now) for offer in found]
        # Whether they may answer is asked once for a room, and only where they were asked.
        rooms = {offer.place for offer in shown if offer.can_pick}
        speaks = {room for room in rooms if await self._may_speak(viewer, room)}
        return tuple(replace(offer, can_pick=offer.can_pick and offer.place in speaks)
                     for offer in shown)

    async def on_threads(
        self, viewer: str, unit: str, anchors: Collection[str],
    ) -> tuple[Mapping[str, ShownOffer], bool]:
        """The open offer of each thread by its anchor, one the viewer has still to answer before
        any other, then the one that closes first; and whether every one was found, which a step
        with very many links prevents. Raises when it cannot be told."""
        waiting = await self._holders.waiting(unit) if self._taken and anchors else ()
        if not waiting:
            return {}, True
        now, whole = self._guard.read_clock(), True

        async def _work(read: MemberRead) -> list[_Found]:
            nonlocal whole
            found = [offer for part in _steps(waiting, _OPENED)
                     for offer in await _admitted(read, part) if offer.is_open(now)]
            matters, whole = await _matters(
                read, (offer.holder.graph_id for offer in found), anchors)
            return [replace(offer, matters=on) for offer in found
                    if (on := matters[offer.holder.graph_id])]

        best: dict[str, ShownOffer] = {}
        for offer in sorted(await self._read(viewer, unit, now, _work), key=lambda offer: (
                not offer.can_pick or offer.mine is not None, *_place(offer.until, offer.id))):
            for anchor in offer.matters:
                best.setdefault(anchor, offer)
        return best, whole

    async def list_offers(
        self, viewer: str, *, unit: str, cursor: str | None = None, limit: int = MAX_PAGE_LIMIT,
    ) -> Read[Page[ShownOffer]]:
        """The open offers of a unit the viewer may see, the one that closes first before others."""
        after = _from_cursor(cursor) if cursor is not None else None

        async def _answer() -> Page[ShownOffer]:
            now = self._guard.read_clock()
            waiting = sorted(await self._holders.waiting(unit),
                             key=lambda pair: _place(pair.until, pair.offer))
            if after is not None:
                waiting = [pair for pair in waiting if _place(pair.until, pair.offer) > after]

            async def _work(read: MemberRead) -> list[_Found]:
                found: list[_Found] = []
                for part in _steps(waiting, _OPENED):
                    found += [offer for offer in await _admitted(read, part) if offer.is_open(now)]
                    if len(found) > limit:
                        break
                return found[:limit + 1]

            shown = await self._read(viewer, unit, now, _work)
            page = shown[:limit]
            return Page(items=page, order=_ORDER, complete=True,
                        next_cursor=_cursor(page[-1]) if len(shown) > limit else None)

        return await self._guard.answer(_answer)

    async def get_offer(self, viewer: str, *, offer_id: str) -> Read[ShownOffer]:
        """One offer, or nothing found: an offer whose matter the viewer may not see, one that is
        gone and one that never was answer the same."""
        async def _answer() -> ShownOffer:
            held = None if "\x00" in offer_id else await self._holders.holder(offer_id)
            if held is None:
                raise NotVisible
            unit, intention = held
            shown = await self._read(viewer, unit, self._guard.read_clock(), lambda read: (
                _admitted(read, (WaitingOffer(offer_id, intention),))))
            if not shown:
                raise NotVisible
            return shown[0]

        return await self._guard.answer(_answer)

    def _render(
        self, unit: str, found: _Found, people: Mapping[str, ActivePerson], now: datetime,
    ) -> ShownOffer:
        body, picks = found.body, found.body["picks"]
        state: OfferState = ("open" if found.is_open(now) else
                             "closed" if found.replacement is None else "replaced")
        asked_as = tuple(person for person in body["asked"] if person in found.mine)
        room = NamedRoom.of(found.place, self._room_label, self._primary_room)
        return ShownOffer(
            id=found.head.graph_id, intention=found.holder.graph_id, unit=unit, place=found.place,
            question=self._guard.safe_text(body["question"]),
            options=tuple(ShownOption(
                option["ref"], self._guard.safe_text(option["label"]), _people(
                    (pick["by"] for pick in picks.values() if pick["option"] == option["ref"]),
                    people)) for option in body["options"]),
            people=_people(body["asked"], people),
            room=replace(room, name=self._guard.safe_text(room.name) if room.name else None),
            kind=body["offer"], state=state, until=found.until, asked_as=asked_as,
            replacement=found.replacement, matters=found.matters,
            can_pick=self._taken and state == "open" and bool(asked_as),
            mine=next((picks[person]["option"] for person in asked_as if person in picks), None))


def _named(body: Mapping[str, Any]) -> Iterable[str]:
    return (*body.get("asked", ()), *(pick["by"] for pick in body.get("picks", {}).values()))


def _people(ids: Iterable[str], people: Mapping[str, ActivePerson]) -> tuple[ActivePerson, ...]:
    return tuple({people[i].id: people[i] for i in ids if i in people}.values())
