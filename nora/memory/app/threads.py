"""Read use case for `GET /v1/graph/threads`: the matters going on in a unit, for one member.

Everything is computed from the rows and edges the member authority admits, and from
nothing else (docs/design/web/threads.md «Who sees a thread»). Access is asked when the
read opens and again before release; a change in between makes the read unavailable.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime
from typing import Literal, TypeVar

from nora.domain.api import MAX_PAGE_LIMIT, NamedRoom, Page, Read
from nora.domain.managed_ports import BindingStore
from nora.domain.sent import SentThing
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
    in_turns,
    now_utc,
)
from nora.memory.app.member_reads import (
    MemberAccess,
    MemberGraph,
    Walk,
    claim_names,
    ending,
    named_people,
    owed_to,
    raw_text,
    read_twice,
    reasoning,
    row_identities,
    row_people,
)
from nora.memory.app.sent_things import Sent, said_in, screened, sent_with
from nora.memory.app.thread_events import each_once, event_of, held_event, lies_in, span
from nora.memory.app.thread_evidence import (
    NORA,
    author_of,
    closers_of,
    evidence_of,
    form_of,
    newest_pictures,
    shows,
)
from nora.memory.app.thread_shape import HOPS, chains_of, linked, shape_of, with_matters
from nora.memory.domain.events import Event, EventKey, EventPlace, PartOfDay
from nora.memory.domain.graph import EdgeType
from nora.memory.domain.matters import overdue, stated_sort
from nora.memory.domain.member_scope import shared_room
from nora.memory.domain.query_engine import (
    DeedAccount,
    GraphReadBudget,
    GraphRow,
    ReadProjection,
)
from nora.memory.domain.query_engine import (
    MemberGraphRead as MemberRead,
)
from nora.memory.domain.threads import (
    ThreadKey,
    due_at,
    earlier_parts,
    ended_at,
    is_open,
    is_open_intention,
    is_part,
    is_past,
    is_situation,
    owed_at,
    parse_address,
    said_at,
    stop_refusal,
    thread_address,
    waits_on,
)

_SOURCE = "graph.threads"
_ORDER = "owed_at,waits_on_viewer desc,changed_at desc,id"
_EVENT_ORDER = "event_begins_at,id"
#: One read's work: the candidates it examines, revision hops, edges and rows it admits.
THREAD_BUDGET = GraphReadBudget(
    anchors=200, candidates=200, revision_hops=HOPS, edges=400, rows=400, seconds=5.0,
)
_HELD: tuple[EdgeType, ...] = ("serves", "rests_on", "draws_on")
_CLAIM_STATES = {"live": "current", "awaiting_weighing": "disputed", "retired": "retired",
                 "ended": "retired"}
_OUTCOMES = frozenset({"answered", "silent", "failed", "cut_off"})

log = logging.getLogger("nora.memory.threads")

T = TypeVar("T")
#: A saved place by its circle, empty for one of the unit's own, and its id there; and the ids of
#: those a viewer may be told.
PlaceKey = tuple[str, str]
PlaceIds = Callable[[str, Collection[PlaceKey]], Awaitable[Mapping[PlaceKey, str]]]
ThreadKind = Literal["intention", "situation"]
ThreadState = Literal["open", "settled"]
Whose = Literal["people", "nora"]
ClaimState = Literal["current", "disputed", "retired"]


@dataclass(frozen=True)
class ShownRow:
    """A row a thread rests on: what was said, seen or counted, with who and when."""

    id: str
    text: str | None
    at: datetime | None
    by: ActivePerson | None
    part: str | None
    reasoning: str | None
    state: ClaimState | None
    items_since: int | None
    title: str | None = None
    summary: str | None = None
    #: One word for what it is, whether Nora said it herself, and the shared room it is of.
    form: str | None = None
    by_nora: bool = False
    room: NamedRoom | None = None
    attached: tuple[SentThing, ...] = ()


@dataclass(frozen=True)
class ShownNext:
    id: str
    text: str | None
    people: tuple[ActivePerson, ...]
    next_delivery_at: datetime | None
    #: Its own address, where it can be opened and stopped by itself.
    thread: str | None = None


@dataclass(frozen=True)
class ShownPart:
    """An open matter that hangs under the thread's."""

    id: str
    thread: str
    text: str | None
    title: str | None
    summary: str | None
    sort: str | None
    people: tuple[ActivePerson, ...]
    at: datetime | None
    #: Whether a newer part of its sort says how it stands now, or it is over or quiet itself.
    earlier: bool


@dataclass(frozen=True)
class ShownClosed:
    id: str
    text: str | None
    ending: str | None
    ended_at: datetime | None
    closed_by: ShownRow | None


@dataclass(frozen=True)
class ShownDeed:
    """A deed's account: its code-written sentence, outcome and time."""

    text: str | None
    outcome: str | None
    incomplete: bool
    at: datetime | None


@dataclass(frozen=True)
class ShownPlace:
    """A place of an event by the name it was given, with its id for who may be told it, and the
    latitude and longitude that a map search gave for a public one."""

    id: str | None
    name: str | None
    point: tuple[float, float] | None = None
    words: str | None = None


@dataclass(frozen=True)
class ShownEvent:
    """When and where it takes place, as Nora was told, and who asked for it."""

    since: datetime | None
    until: datetime | None
    day: date | None
    part_of_day: PartOfDay | None
    places: tuple[ShownPlace, ...]
    created_by: ActivePerson | None
    #: Whether `day` is the one it has to be done by, and whether that has passed.
    due: bool = False
    overdue: bool = False


@dataclass(frozen=True)
class ShownOwed:
    """Who has to do a matter and for whom: a person or Nora, each only where they can be named."""

    by: ActivePerson | None = None
    by_nora: bool = False
    to: ActivePerson | None = None
    to_nora: bool = False


@dataclass(frozen=True)
class ShownThread:
    id: str
    unit: str
    anchor: str
    room: NamedRoom | None
    kind: ThreadKind
    text: str | None
    state: ThreadState
    reasoning: str | None
    asserted_at: datetime | None
    items_since: int | None
    people: tuple[ActivePerson, ...]
    next_delivery_at: datetime | None
    changed_at: datetime
    #: Whose request the matter's current revision answers, when somebody asked for it.
    changed_by: ActivePerson | None
    ending: str | None
    ended_at: datetime | None
    rests_on: tuple[ShownRow, ...]
    next: tuple[ShownNext, ...]
    happened: tuple[ShownClosed | ShownDeed, ...]
    #: Whether the viewer may stop it, and whether a person's own stop ended it.
    stoppable: bool
    stopped: bool
    key: ThreadKey
    #: Whom an intention is owed to: a person's id or `nora`.
    owed_to: str | None
    event: ShownEvent | None = None
    owed: ShownOwed | None = None
    #: What a situation is called, and the span it holds in; an intention says when in its event.
    title: str | None = None
    summary: str | None = None
    since: datetime | None = None
    until: datetime | None = None
    #: A matter between the people, or what Nora owes or follows by herself.
    whose: Whose = "people"
    #: Of what sort a situation is, as its writer said.
    sort: str | None = None
    parts: tuple[ShownPart, ...] = ()
    #: In a list, a few of the newest pictures that came with what it rests on.
    pictures: tuple[SentThing, ...] = ()


@dataclass(frozen=True)
class _Draft:
    """A thread as the snapshot saw it, before the names of its people are looked up."""

    unit: str
    anchor: GraphRow
    kids: tuple[GraphRow, ...]
    #: The open matters that hang under it, and the steps that are threads by their own address.
    parts: tuple[GraphRow, ...]
    alone: frozenset[str]
    rests: tuple[GraphRow, ...]
    closers: Mapping[str, GraphRow]
    deeds: tuple[DeedAccount, ...]
    counts: Mapping[str, int | None]
    sent: Sent
    now: datetime
    key: ThreadKey
    names: tuple[str, ...]
    event: Event | None
    asker: str | None
    #: The rooms whose name may be shown; none when the anchor was said in a direct room.
    rooms: Collection[RoomKey]
    stoppable: bool
    stopped: bool = False
    complete: bool = True
    #: The rows it rests on, and for a list the newest pictures they came with.
    cited: tuple[GraphRow, ...] = ()
    pictures: tuple[SentThing, ...] = ()

    @property
    def saved_places(self) -> tuple[PlaceKey, ...]:
        """The saved places its event names, whoever may be told which they are."""
        return tuple((place.circle_id or "", place.place_id)
                     for place in (self.event.places if self.event else ())
                     if place.place_id is not None)

    @property
    def over(self) -> bool:
        """Whether it is a matter that no longer goes on, by what the viewer may see alone."""
        return is_situation(self.anchor) and is_past(self.anchor, self.kids, self.now, *self.parts)

    def event_key(self) -> EventKey:
        """Its place among the threads whose event has a time."""
        span = self.event.span() if self.event else None
        if span is None:
            raise ValueError("the event has no time")
        return EventKey(span[0], self.key.address)


@dataclass(frozen=True, slots=True)
class NamedThread:
    """What a thread is called, or its sentence, and the current row that anchors it."""

    graph_id: str
    text: str


class ThreadReads:
    def __init__(
        self,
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
    ) -> None:
        if read_timeout <= 0:
            raise ValueError("read_timeout must be positive")
        self._graph = graph
        self._viewer_access = viewer_access
        self._room_label = room_label
        self._primary_room = primary_room
        self._place_ids = place_ids
        self._timeout = read_timeout
        self._guard = ReleaseGuard(source=_SOURCE, bindings=bindings, screen=screen, clock=clock)

    async def list_threads(
        self, viewer: str, *, unit: str, room: str | None = None, since: datetime | None = None,
        until: datetime | None = None, cursor: str | None = None, limit: int = MAX_PAGE_LIMIT,
    ) -> Read[Page[ShownThread]]:
        """The unit's open threads, or with `room`, a room's handle, those from that room. With
        `since` or `until`, only those whose event lies in that span, in the order they begin."""
        coming = since is not None or until is not None
        place: Callable[[_Draft], ThreadKey | EventKey] = (
            _Draft.event_key if coming else lambda draft: draft.key)
        after = None if cursor is None else (
            EventKey if coming else ThreadKey).from_cursor(cursor).sort()

        async def _work(read: MemberRead, walk: Walk) -> tuple[list[_Draft], bool, bool]:
            key = None if room is None else shared_room(
                read.scope, read.snapshot.room_units, room)
            if room is not None and key is None:
                raise NotVisible
            held = walk.take(await read.anchor_candidates(key, with_event=coming))
            candidates = tuple(row for row in held if is_open(row) and (
                not coming or lies_in(row, held_event(row, walk), walk, since, until)))
            now = self._guard.read_clock()
            if coming:  # A matter is told by its own name, though only a part says the day.
                candidates, shape = await with_matters(read, walk, candidates, now, key)
            else:
                shape = await shape_of(read, walk, candidates, now)
            stands = shape.anchors if coming else shape.listed
            anchors = tuple(row for row in candidates if stands(row, now))
            drafts = [draft for draft in await _assemble(read, walk, anchors, now)
                      if not draft.over]
            if coming:
                alone = each_once({d.anchor.graph_id: d.event for d in drafts}, anchors, shape, now)
                drafts = [d for d in drafts if d.anchor.graph_id in alone
                          and lies_in(d.anchor, d.event, walk, since, until)]
            drafts.sort(key=lambda draft: place(draft).sort())
            if after is not None:
                drafts = [d for d in drafts if place(d).sort() > after]
            page = drafts[:limit]
            seen = await newest_pictures(read, {d.key.address: d.cited for d in page})
            return ([replace(d, pictures=(seen or {}).get(d.key.address, ())) for d in page],
                    len(drafts) > limit, walk.complete and seen is not None)

        async def _answer() -> Page[ShownThread]:
            (drafts, more, complete), page = await self._read(
                viewer, unit, _work, lambda found: found[0])
            return Page(items=page, order=_EVENT_ORDER if coming else _ORDER, complete=complete,
                        next_cursor=place(drafts[-1]).cursor() if more else None)

        return await self._guard.answer(_answer)

    async def get_thread(self, viewer: str, *, thread_id: str) -> Read[ShownThread]:
        address = parse_address(thread_id)
        if address is None:
            return await self._guard.answer(_nothing)
        unit, anchor = address

        async def _work(read: MemberRead, walk: Walk) -> _Draft:
            now = self._guard.read_clock()
            row = await reach_anchor(read, walk, anchor, now)
            (draft,) = await _assemble(read, walk, (row,), now, detail=True)
            stopped = ending(row) == "dropped" and bool(
                walk.take(await read.stopped((row.graph_id,))))
            return replace(draft, stopped=stopped, complete=walk.complete)

        shown: list[_Draft] = []

        async def _answer() -> ShownThread:
            draft, (thread,) = await self._read(
                viewer, unit, _work, lambda found: (found,), detail=True)
            shown.append(draft)
            return thread

        return await self._guard.answer(_answer, complete=lambda: all(d.complete for d in shown))

    async def name_threads(
        self, viewer: str, *, unit: str, ids: tuple[str, ...],
    ) -> Read[Mapping[str, NamedThread]]:
        """The sentence of each thread of `unit` among the addresses `ids` that the viewer may
        see, by the address asked; at most `THREAD_BUDGET.anchors` of them. One that a bound
        leaves unsettled is left out alone."""
        asked = {key: held[1] for key in ids
                 if (held := parse_address(key)) is not None and held[0] == unit}

        async def _work(read: MemberRead, walk: Walk) -> dict[str, NamedThread]:
            reached = dict(walk.take(await read.current(tuple(dict.fromkeys(asked.values())))))
            rows = walk.take(await read.open_rows(tuple(dict.fromkeys(
                row.graph_id for row in reached.values()))))
            threads = await _settled_among(read, rows, self._guard.read_clock())
            named = {row.graph_id: NamedThread(row.graph_id, claim_names(
                         row, text, self._guard.safe_text).title or text)
                     for row in rows if row.graph_id in threads and (text := self._text(row))}
            return {key: named[head.graph_id] for key, anchor in asked.items()
                    if (head := reached.get(anchor)) is not None and head.graph_id in named}

        async def _answer() -> Mapping[str, NamedThread]:
            return (await self._read(viewer, unit, _work, lambda _: ()))[0] if asked else {}

        return await self._guard.answer(_answer)

    async def _read(
        self, viewer: str, unit: str, work: Callable[[MemberRead, Walk], Awaitable[T]],
        drafts: Callable[[T], Collection[_Draft]], *, detail: bool = False,
    ) -> tuple[T, tuple[ShownThread, ...]]:
        shown: list[ShownThread] = []

        async def _show(found: T, people: Mapping[str, ActivePerson]) -> None:
            places = await self._told_places(viewer, drafts(found))
            shown.extend(await in_turns(drafts(found), lambda draft: self._render(
                draft, people, places, detail=detail)))

        found, _ = await read_twice(
            self._graph, self._guard, self._viewer_access, self._timeout, THREAD_BUDGET,
            viewer, unit, lambda read: work(read, Walk()),
            lambda found: (name for draft in drafts(found) for name in draft.names), _show,
        )
        return found, tuple(shown)

    async def _told_places(
        self, viewer: str, drafts: Collection[_Draft],
    ) -> Mapping[PlaceKey, str]:
        """The ids of the saved places `viewer` may be told; none when they cannot be read."""
        # Half of the read's time, so that a slow answer withholds a place and no thread.
        named = tuple({key for draft in drafts for key in draft.saved_places})
        if self._place_ids is None or not named:
            return {}
        try:
            async with asyncio.timeout(self._timeout / 2):
                return await self._place_ids(viewer, named)
        except Exception as exc:  # noqa: BLE001 — a place is withheld; names nobody and no place
            log.warning("%s: places withheld, error=%s", _SOURCE, type(exc).__name__)
            return {}

    def _found(self, place: EventPlace) -> tuple[tuple[float, float] | None, str | None]:
        """Its point and what to search for; a saved place says neither, for it may be hidden."""
        if place.place_id is not None:
            return None, None
        return place.point, place.town and self._guard.safe_text(f"{place.name} {place.town}")

    def _event(
        self, draft: _Draft, people: Mapping[str, ActivePerson], places: Mapping[PlaceKey, str],
    ) -> ShownEvent | None:
        event = draft.event
        if event is None:
            return None
        return ShownEvent(
            since=event.since, until=event.until, day=event.day, part_of_day=event.part_of_day,
            places=tuple(ShownPlace(
                places.get((place.circle_id or "", place.place_id or "")),
                self._guard.safe_text(place.name), *self._found(place)) for place in event.places),
            created_by=people.get(event.created_by) if event.created_by else None,
            due=event.due,
            overdue=event.due and is_open(draft.anchor) and overdue(event.day, draft.now),
        )

    def _render(
        self, draft: _Draft, people: Mapping[str, ActivePerson],
        places: Mapping[PlaceKey, str], *, detail: bool = False,
    ) -> ShownThread:
        anchor, kids, now = draft.anchor, draft.kids, draft.now
        # An ended intention's header is its account alone: sentence, people, ending, time.
        account = anchor.kind == "intention" and not is_open(anchor)
        text = self._text(anchor)
        names = claim_names(anchor, text, self._guard.safe_text)
        since, until = span(anchor)
        earlier = earlier_parts(draft.parts, now)
        return ShownThread(
            id=draft.key.address, unit=draft.unit, anchor=anchor.graph_id,
            room=self._guard.room(anchor.origin_room, draft.rooms, self._room_label,
                                  self._primary_room),
            kind="intention" if anchor.kind == "intention" else "situation",
            text=text, state="open" if is_open(anchor) else "settled",
            reasoning=None if account else reasoning(anchor),
            asserted_at=None if account else _told(anchor),
            ending=ending(anchor), ended_at=None if is_open(anchor) else ended_at(anchor),
            items_since=draft.counts.get(anchor.graph_id),
            people=tuple({person.id: person for row in (anchor, *draft.parts)
                          for person in row_people(row, people)}.values()),
            next_delivery_at=due_at(anchor, now) if is_open_intention(anchor) else None,
            changed_at=draft.key.changed_at,
            changed_by=people.get(draft.asker) if draft.asker is not None else None,
            rests_on=tuple(
                shown for row in draft.rests if (
                    shown := self._row(row, people, draft.counts, draft.rooms, draft.sent)
                ).text is not None or shown.attached),
            next=tuple(ShownNext(
                k.graph_id, self._text(k), row_people(k, people), due_at(k, now),
                thread_address(draft.unit, k.graph_id) if k.graph_id in draft.alone else None,
            ) for k in kids if is_open_intention(k)),
            happened=(
                *[ShownClosed(k.graph_id, self._text(k), ending(k), ended_at(k), self._closer(
                    draft.closers.get(k.graph_id), people, draft.counts))
                  for k in kids if k.state == "ended"],
                *[self._deed(d) for d in draft.deeds],
            ) if detail else (),
            stoppable=draft.stoppable, stopped=draft.stopped,
            key=draft.key, owed_to=owed_to(anchor, people),
            event=self._event(draft, people, places), owed=_owed(anchor, people),
            title=names.title, summary=names.summary,
            since=since, until=until,
            whose="people" if anchor.kind == "claim" or held_event(anchor, Walk()) else "nora",
            sort=stated_sort((anchor.image or {}).get("sort")) if text else None,
            pictures=draft.pictures,
            parts=tuple(self._part(row, draft.unit, people, row.graph_id in earlier)
                        for row in draft.parts),
        )

    def _part(
        self, row: GraphRow, unit: str, people: Mapping[str, ActivePerson], earlier: bool,
    ) -> ShownPart:
        text = self._text(row)
        names = claim_names(row, text, self._guard.safe_text)
        return ShownPart(
            row.graph_id, thread_address(unit, row.graph_id), text, names.title, names.summary,
            stated_sort((row.image or {}).get("sort")), row_people(row, people), said_at(row),
            earlier)

    def _text(self, row: GraphRow) -> str | None:
        raw = said_in(row) if row.source == "messages" else raw_text(row)
        return self._guard.safe_text(raw) if raw else None

    def _row(
        self, row: GraphRow, people: Mapping[str, ActivePerson],
        counts: Mapping[str, int | None], rooms: Collection[RoomKey] = (),
        sent: Sent | None = None,
    ) -> ShownRow:
        author, claim = author_of(row), row.kind == "claim"
        text = self._text(row)
        names = claim_names(row, text, self._guard.safe_text)
        return ShownRow(
            id=row.graph_id, text=text, title=names.title, summary=names.summary, at=_at(row),
            by=people.get(author) if author is not None else None,
            form=form_of(row), by_nora=author == NORA,
            room=self._guard.room(row.origin_room, rooms, self._room_label, self._primary_room)
            if row.kind == "item" else None,
            part=row.part if claim else None, reasoning=reasoning(row) if claim else None,
            state=_CLAIM_STATES.get(row.state) if claim else None,  # type: ignore[arg-type]
            items_since=counts.get(row.graph_id),
            attached=screened((sent or {}).get(row.graph_id, ()), self._guard.safe_text),
        )

    def _closer(
        self, row: GraphRow | None, people: Mapping[str, ActivePerson],
        counts: Mapping[str, int | None],
    ) -> ShownRow | None:
        return None if row is None else self._row(row, people, counts)

    def _deed(self, deed: DeedAccount) -> ShownDeed:
        text = self._guard.safe_text(deed.text) if deed.text else None
        outcome = deed.outcome if deed.outcome in _OUTCOMES else None
        return ShownDeed(text=text, outcome=outcome, incomplete=deed.incomplete, at=deed.at)


def _owed(row: GraphRow, people: Mapping[str, ActivePerson]) -> ShownOwed | None:
    image = row.image or {}
    by, to = (image.get(name) if row.kind == "claim" else None for name in ("owed_by", "owed_to"))
    owed = ShownOwed(people.get(by or ""), by == NORA, people.get(to or ""), to == NORA)
    return None if owed == ShownOwed() else owed


async def _assemble(
    read: MemberRead, walk: Walk, anchors: tuple[GraphRow, ...], now: datetime, *,
    detail: bool = False,
) -> list[_Draft]:
    """Each anchor's thread; a list reads only what orders it, a detail all it shows."""
    if not anchors:
        return []
    projection: ReadProjection = "content" if detail else "structure"
    chains = await chains_of(read, walk, anchors)
    every = tuple(dict.fromkeys(key for chain in chains.values() for key in chain))
    owner = {key: anchor for anchor, chain in chains.items() for key in chain}
    children: dict[str, list[str]] = {a.graph_id: [] for a in anchors}
    rests: dict[str, list[str]] = {a.graph_id: [] for a in anchors}
    hung: dict[str, list[str]] = {a.graph_id: [] for a in anchors}
    # What holds the thread together is read apart from what it cites, which may be very much.
    for edge in (*(await linked(read, walk, every, _HELD))[0],
                 *(await linked(read, walk, children, ("cites",)))[0]):
        if edge.type in ("serves", "rests_on") and edge.target in owner:
            children[owner[edge.target]].append(edge.source)
        elif edge.type == "draws_on" and edge.target in owner:
            hung[owner[edge.target]].append(edge.source)
        elif edge.type != "serves" and edge.source in children:
            rests[edge.source].append(edge.target)
    alone = await _below_steps(read, walk, anchors, children)
    parts = await _parts(read, walk, hung, now)
    reached = {row.graph_id: row for row in walk.take(await read.open_rows(tuple(dict.fromkeys(
        key for keys in (*children.values(), *rests.values()) for key in keys)),
        projection=projection))}
    if not detail:
        # An open next step's schedule and condition order the list: only those load content.
        child_ids = {key for keys in children.values() for key in keys}
        due = tuple(key for key, row in reached.items()
                    if key in child_ids and is_open_intention(row))
        reached.update({row.graph_id: row for row in walk.take(await read.open_rows(due))})
    kids = {a: [reached[k] for k in dict.fromkeys(keys) if k in reached
                and reached[k].kind == "intention" and reached[k].state in ("open", "ended")]
            for a, keys in children.items()}
    closers = {key: row for key, row in (await closers_of(
        read, walk, [k for ks in kids.values() for k in ks if k.state == "ended"], projection,
    )).items() if shows(read, row)}
    served = tuple(dict.fromkeys((*every, *(k.graph_id for ks in kids.values() for k in ks))))
    deeds = walk.take(await read.deed_accounts(served, projection=projection))
    askers = dict(walk.take(await read.changed_by(
        tuple(a.graph_id for a in anchors if a.kind == "intention" and a.replaces))))
    kid_owner = {k.graph_id: a for a, ks in kids.items() for k in ks}
    shown_rests = {a: [reached[k] for k in dict.fromkeys(keys) if k in reached
                       and shows(read, reached[k])] for a, keys in rests.items()}
    counted = [a for a in anchors if is_situation(a)]
    evidence: dict[str, tuple[GraphRow, ...]] = {}
    sent: Sent = {}
    if detail:
        evidence = {a: await evidence_of(read, walk, keys, reached) for a, keys in rests.items()}
        counted += [*(row for rows in evidence.values() for row in rows), *closers.values()]
        sent = await sent_with(read, [row for rows in evidence.values() for row in rows])
    counts = await _counts(read, walk, counted)
    drafts = []
    for anchor in anchors:
        key = anchor.graph_id
        own_deeds = tuple(d for d in deeds
                          if (owner.get(d.intention) or kid_owner.get(d.intention)) == key)
        own_closers = {k.graph_id: closers[k.graph_id] for k in kids[key]
                       if k.graph_id in closers}
        times = [*(_changed(row) for row in (anchor, *parts[key], *kids[key],
                                              *shown_rests[key], *own_closers.values())),
                 *(d.at for d in own_deeds)]
        changed = max((at for at in times if at is not None), default=now)
        if not is_open(anchor) and (end := ended_at(anchor)) is not None:
            changed = end
        address = thread_address(read.scope.unit, key)
        event = event_of(anchor, (k for k in kids[key] if is_open_intention(k)), parts[key],
                         walk, now)
        named = (anchor, *parts[key], *(k for k in kids[key] if detail or is_open_intention(k)))
        if detail:
            named += (*evidence[key], *own_closers.values())
        drafts.append(_Draft(
            unit=read.scope.unit, anchor=anchor, kids=tuple(kids[key]), parts=parts[key],
            alone=alone.intersection(k.graph_id for k in kids[key]),
            rests=evidence.get(key, ()), closers=own_closers, deeds=own_deeds, counts=counts,
            sent=sent, now=now, key=ThreadKey(owed_at((anchor, *kids[key]), now),
                                   waits_on((anchor, *kids[key]), read.scope.viewer_ids),
                                   changed, address),
            names=(*(person for row in named for person in row_identities(row)),
                   *named_people(anchor),
                   *((event.created_by,) if event and event.created_by else ()),
                   *((askers[key],) if key in askers else ()),
                   *(who for row in evidence.get(key, ()) if (who := author_of(row)))),
            event=event, asker=askers.get(key),
            cited=tuple(reached[k] for k in dict.fromkeys(rests[key]) if k in reached),
            rooms=() if read.from_direct_room(anchor) else read.snapshot.rooms,
            stoppable=stop_refusal(anchor, read.scope.viewer_ids) is None,
        ))
    return drafts


async def _below_steps(
    read: MemberRead, walk: Walk, anchors: tuple[GraphRow, ...], children: dict[str, list[str]],
) -> frozenset[str]:
    # Adds to each matter's steps the intentions that serve one of them, and tells which steps
    # serve nothing, so that they are threads by their own address.
    owner = {step: anchor.graph_id for anchor in anchors if is_situation(anchor)
             for step in children[anchor.graph_id]}
    if not owner:
        return frozenset()
    rows = walk.take(await read.open_rows(tuple(owner), projection="structure"))
    chains = await chains_of(read, walk, tuple(row for row in rows if is_open_intention(row)))
    step = {key: head for head, chain in chains.items() for key in chain}
    serving = set()
    for edge in (await linked(read, walk, step, ("serves",)))[0]:
        if edge.target in step:
            children[owner[step[edge.target]]].append(edge.source)
        if edge.source in chains:
            serving.add(edge.source)
    return frozenset(chains.keys() - serving)


async def _parts(
    read: MemberRead, walk: Walk, hung: Mapping[str, list[str]], now: datetime,
) -> dict[str, tuple[GraphRow, ...]]:
    """The matters that hang under each anchor, the newest first."""
    ids = tuple(dict.fromkeys(key for keys in hung.values() for key in keys))
    rows = {row.graph_id: row for row in walk.take(await read.open_rows(ids))
            if is_part(row, now)} if ids else {}
    newest = sorted(rows.values(), key=lambda row: (said_at(row) or now, row.graph_id),
                    reverse=True)
    return {anchor: tuple(row for row in newest if row.graph_id in keys and row.graph_id != anchor)
            for anchor, keys in hung.items()}


async def _nothing() -> ShownThread:
    raise NotVisible


async def reach_anchor(
    read: MemberRead, walk: Walk, anchor: str, now: datetime,
) -> GraphRow:
    """The current revision of the row an address names, with content, when it is or was the
    anchor of a thread the viewer may see; NotVisible for every other."""
    found = await read.current((anchor,))
    reached = dict(walk.take(found))
    if anchor not in reached:
        # A bound that stopped the walk to the anchor leaves it unknown, not absent.
        raise Unsettled if found.status == "partial" else NotVisible
    opened = walk.take(await read.open_rows((reached[anchor].graph_id,)))
    if len(opened) != 1 or await thread_of(read, opened[0], now) is None:
        raise NotVisible
    return opened[0]


async def thread_of(read: MemberRead, row: GraphRow, now: datetime) -> str | None:
    """The address of the thread `row` anchors, or anchored when it ended, else None."""
    threads = await _threads_among(read, (row,), now)
    if threads is None:
        raise Unsettled
    if row.graph_id not in threads:
        return None
    return thread_address(read.scope.unit, row.graph_id)


async def _settled_among(
    read: MemberRead, rows: tuple[GraphRow, ...], now: datetime,
) -> frozenset[str]:
    """`_threads_among` by halves, so that a row past a bound on its own costs only itself."""
    if (found := await _threads_among(read, rows, now)) is not None:
        return found
    if len(rows) == 1:
        return frozenset()
    half = len(rows) // 2
    return (await _settled_among(read, rows[:half], now)
            | await _settled_among(read, rows[half:], now))


async def _threads_among(
    read: MemberRead, rows: tuple[GraphRow, ...], now: datetime,
) -> frozenset[str] | None:
    """Which of `rows` anchor a thread, or anchored one when they ended; None when a bound cut."""
    shape = Walk()
    found = await shape_of(read, shape, rows, now, content=True)
    if not shape.complete:
        return None
    return frozenset(row.graph_id for row in rows if found.anchors(row, now))


async def _counts(
    read: MemberRead, walk: Walk, rows: Iterable[GraphRow],
) -> dict[str, int | None]:
    """Items since each claim, one count per viewable room; a failed count fails the read."""
    by_room: dict[str, list[GraphRow]] = {}
    for row in rows:
        if row.kind == "claim" and row.origin_room is not None and _told(row) is not None:
            by_room.setdefault(row.origin_room, []).append(row)
    counts: dict[str, int | None] = {}
    for room, claims in by_room.items():
        result = await read.items_since(room, tuple(
            at for claim in claims if (at := _told(claim)) is not None))
        if result.status == "unavailable" and result.cause != "reading_room_unavailable":
            raise Unsettled
        # One past what is counted is None and says so itself: no thread is missing for it.
        for claim, total in zip(claims, result.values, strict=False):
            counts[claim.graph_id] = total
    return counts


def _changed(row: GraphRow) -> datetime | None:
    """When a row last changed; an ended intention shows its end, never when it was said."""
    return ended_at(row) if _ended_intention(row) else _told(row)


def _told(row: GraphRow) -> datetime | None:
    """When a row was written; a claim that was only dated later, when it was told."""
    return said_at(row) if row.kind == "claim" else row.asserted_at


def _at(row: GraphRow) -> datetime | None:
    return ended_at(row) if _ended_intention(row) else row.event_time or row.asserted_at


def _ended_intention(row: GraphRow) -> bool:
    return row.kind == "intention" and row.state == "ended"
