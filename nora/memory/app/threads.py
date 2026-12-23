"""Read use case for `GET /v1/graph/threads`: the matters going on in a unit, for one member.

Everything is computed from the rows and edges the member authority admits, and from
nothing else (docs/design/web/threads.md «Who sees a thread»). Access is asked when the
read opens and again before release; a change in between makes the read unavailable.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal, TypeVar

from nora.domain.api import MAX_PAGE_LIMIT, NamedRoom, Page, Read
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
from nora.memory.app.member_reads import (
    MemberAccess,
    MemberGraph,
    ending,
    named_people,
    owed_to,
    raw_text,
    read_twice,
    reasoning,
    row_identities,
    row_people,
)
from nora.memory.domain.graph import EdgeType
from nora.memory.domain.member_scope import shared_room
from nora.memory.domain.query_engine import (
    DeedAccount,
    GraphReadBudget,
    GraphReadResult,
    GraphRow,
    ReadProjection,
)
from nora.memory.domain.query_engine import (
    MemberGraphRead as MemberRead,
)
from nora.memory.domain.threads import (
    ThreadKey,
    due_at,
    ended_at,
    is_anchor,
    is_open,
    is_open_intention,
    is_situation,
    owed_at,
    parse_address,
    stop_refusal,
    thread_address,
    waits_on,
    was_anchor,
)

_SOURCE = "graph.threads"
_ORDER = "owed_at,waits_on_viewer desc,changed_at desc,id"
#: One read's work: the candidates it examines, revision hops, edges and rows it admits.
THREAD_BUDGET = GraphReadBudget(
    anchors=200, candidates=200, revision_hops=8, edges=400, rows=400, seconds=5.0,
)
_SHAPE: tuple[EdgeType, ...] = ("serves", "rests_on")
_REACH: tuple[EdgeType, ...] = ("serves", "rests_on", "draws_on", "cites")
_RESTS: frozenset[str] = frozenset({"rests_on", "draws_on", "cites"})
#: What a thread may show of a row it reaches: never a pass's output, act or deed item.
_SHOWN_SOURCES = frozenset({"claim", "messages", "graph_exchange", "intention"})
_RAW_WORDS = frozenset({"messages", "graph_exchange"})
_CLAIM_STATES = {"live": "current", "awaiting_weighing": "disputed", "retired": "retired",
                 "ended": "retired"}
_OUTCOMES = frozenset({"answered", "silent", "failed", "cut_off"})

T = TypeVar("T")
ThreadKind = Literal["intention", "situation"]
ThreadState = Literal["open", "settled"]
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


@dataclass(frozen=True)
class ShownNext:
    id: str
    text: str | None
    people: tuple[ActivePerson, ...]
    next_delivery_at: datetime | None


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


@dataclass(frozen=True)
class _Draft:
    """A thread as the snapshot saw it, before the names of its people are looked up."""

    unit: str
    anchor: GraphRow
    kids: tuple[GraphRow, ...]
    rests: tuple[GraphRow, ...]
    closers: Mapping[str, GraphRow]
    deeds: tuple[DeedAccount, ...]
    counts: Mapping[str, int | None]
    now: datetime
    key: ThreadKey
    names: tuple[str, ...]
    #: The rooms whose name may be shown; none when the anchor was said in a direct room.
    rooms: Collection[RoomKey]
    stoppable: bool
    stopped: bool = False
    complete: bool = True


@dataclass(frozen=True, slots=True)
class NamedThread:
    """A thread's sentence, and the current row that anchors it."""

    graph_id: str
    text: str


@dataclass
class Walk:
    """What one read reached, and whether any bound stopped it."""

    complete: bool = True

    def take(self, result: GraphReadResult[T]) -> tuple[T, ...]:
        if result.status == "unavailable":
            raise Unsettled
        if result.status == "partial":
            self.complete = False
        return result.values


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
        clock: Callable[[], datetime] = now_utc,
        read_timeout: float = DEFAULT_READ_TIMEOUT_SECONDS,
    ) -> None:
        if read_timeout <= 0:
            raise ValueError("read_timeout must be positive")
        self._graph = graph
        self._viewer_access = viewer_access
        self._room_label = room_label
        self._primary_room = primary_room
        self._timeout = read_timeout
        self._guard = ReleaseGuard(source=_SOURCE, bindings=bindings, screen=screen, clock=clock)

    async def list_threads(
        self, viewer: str, *, unit: str, room: str | None = None, cursor: str | None = None,
        limit: int = MAX_PAGE_LIMIT,
    ) -> Read[Page[ShownThread]]:
        """The unit's open threads, or with `room`, a room's handle, those from that room."""
        after = ThreadKey.from_cursor(cursor) if cursor is not None else None

        async def _work(read: MemberRead, walk: Walk) -> tuple[list[_Draft], bool, bool]:
            key = None if room is None else shared_room(
                read.scope, read.snapshot.room_units, room)
            if room is not None and key is None:
                raise NotVisible
            candidates = tuple(row for row in walk.take(await read.anchor_candidates(key))
                               if is_open(row))
            parents, resting = await _shape(read, walk, candidates)
            anchors = tuple(
                row for row in candidates
                if is_anchor(row, parents.get(row.graph_id, ()), resting.get(row.graph_id, ()))
            )
            drafts = sorted(await _assemble(read, walk, anchors, self._guard.read_clock()),
                            key=lambda draft: draft.key.sort())
            if after is not None:
                drafts = [d for d in drafts if d.key.sort() > after.sort()]
            return drafts[:limit], len(drafts) > limit, walk.complete

        async def _answer() -> Page[ShownThread]:
            (drafts, more, complete), people = await self._read(
                viewer, unit, _work, lambda found: (n for d in found[0] for n in d.names),
            )
            page = tuple(self._render(draft, people) for draft in drafts)
            return Page(items=page, order=_ORDER, complete=complete,
                        next_cursor=page[-1].key.cursor() if more else None)

        return await self._guard.answer(_answer)

    async def get_thread(self, viewer: str, *, thread_id: str) -> Read[ShownThread]:
        address = parse_address(thread_id)
        if address is None:
            return await self._guard.answer(_nothing)
        unit, anchor = address

        async def _work(read: MemberRead, walk: Walk) -> _Draft:
            row = await reach_anchor(read, walk, anchor)
            (draft,) = await _assemble(read, walk, (row,), self._guard.read_clock(), detail=True)
            stopped = ending(row) == "dropped" and bool(
                walk.take(await read.stopped((row.graph_id,))))
            return replace(draft, stopped=stopped, complete=walk.complete)

        shown: list[_Draft] = []

        async def _answer() -> ShownThread:
            draft, people = await self._read(viewer, unit, _work, lambda found: found.names)
            shown.append(draft)
            return self._render(draft, people, detail=True)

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
            threads = await _settled_among(read, rows)
            named = {row.graph_id: NamedThread(row.graph_id, text) for row in rows
                     if row.graph_id in threads and (text := self._text(row))}
            return {key: named[head.graph_id] for key, anchor in asked.items()
                    if (head := reached.get(anchor)) is not None and head.graph_id in named}

        async def _answer() -> Mapping[str, NamedThread]:
            return (await self._read(viewer, unit, _work, lambda _: ()))[0] if asked else {}

        return await self._guard.answer(_answer)

    async def _read(
        self, viewer: str, unit: str, work: Callable[[MemberRead, Walk], Awaitable[T]],
        names: Callable[[T], Iterable[str]],
    ) -> tuple[T, Mapping[str, ActivePerson]]:
        return await read_twice(
            self._graph, self._guard, self._viewer_access, self._timeout, THREAD_BUDGET,
            viewer, unit, lambda read: work(read, Walk()), names,
        )

    def _render(
        self, draft: _Draft, people: Mapping[str, ActivePerson], *, detail: bool = False,
    ) -> ShownThread:
        anchor, kids, now = draft.anchor, draft.kids, draft.now
        # An ended intention's header is its account alone: sentence, people, ending, time.
        account = anchor.kind == "intention" and not is_open(anchor)
        rests = draft.rests if detail else ()
        return ShownThread(
            id=draft.key.address, unit=draft.unit, anchor=anchor.graph_id,
            room=self._guard.room(anchor.origin_room, draft.rooms, self._room_label,
                                  self._primary_room),
            kind="intention" if anchor.kind == "intention" else "situation",
            text=self._text(anchor), state="open" if is_open(anchor) else "settled",
            reasoning=None if account else reasoning(anchor),
            asserted_at=None if account else anchor.asserted_at,
            ending=ending(anchor), ended_at=None if is_open(anchor) else ended_at(anchor),
            items_since=draft.counts.get(anchor.graph_id),
            people=row_people(anchor, people),
            next_delivery_at=due_at(anchor, now) if is_open_intention(anchor) else None,
            changed_at=draft.key.changed_at,
            rests_on=tuple(self._row(row, people, draft.counts) for row in rests),
            next=tuple(ShownNext(k.graph_id, self._text(k), row_people(k, people), due_at(k, now))
                       for k in kids if is_open_intention(k)),
            happened=(
                *[ShownClosed(k.graph_id, self._text(k), ending(k), ended_at(k), self._closer(
                    draft.closers.get(k.graph_id), people, draft.counts))
                  for k in kids if k.state == "ended"],
                *[self._deed(d) for d in draft.deeds],
            ) if detail else (),
            stoppable=draft.stoppable, stopped=draft.stopped,
            key=draft.key, owed_to=owed_to(anchor, people),
        )

    def _text(self, row: GraphRow) -> str | None:
        raw = raw_text(row)
        return self._guard.safe_text(raw) if raw else None

    def _row(
        self, row: GraphRow, people: Mapping[str, ActivePerson],
        counts: Mapping[str, int | None],
    ) -> ShownRow:
        image = row.image or {}
        author = image.get("person_id") if row.source == "messages" else None
        claim = row.kind == "claim"
        return ShownRow(
            id=row.graph_id, text=self._text(row), at=_at(row),
            by=people.get(author) if isinstance(author, str) else None,
            part=row.part if claim else None, reasoning=reasoning(row) if claim else None,
            state=_CLAIM_STATES.get(row.state) if claim else None,  # type: ignore[arg-type]
            items_since=counts.get(row.graph_id),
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


async def _assemble(
    read: MemberRead, walk: Walk, anchors: tuple[GraphRow, ...], now: datetime, *,
    detail: bool = False,
) -> list[_Draft]:
    """Each anchor's thread; a list reads only what orders it, a detail all it shows."""
    if not anchors:
        return []
    projection: ReadProjection = "content" if detail else "structure"
    chains = await _chains(read, walk, anchors)
    every = tuple(dict.fromkeys(key for chain in chains.values() for key in chain))
    edges, _ = await read.edge_batch(every, _REACH)
    owner = {key: anchor for anchor, chain in chains.items() for key in chain}
    children: dict[str, list[str]] = {a.graph_id: [] for a in anchors}
    rests: dict[str, list[str]] = {a.graph_id: [] for a in anchors}
    for edge in (row.edge for row in walk.take(edges) if row.edge is not None):
        if edge.type == "serves" and edge.target in owner:
            children[owner[edge.target]].append(edge.source)
        elif edge.type in _RESTS and edge.source in children:
            rests[edge.source].append(edge.target)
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
    closers = {key: row for key, row in (await _closers(
        read, walk, [k for ks in kids.values() for k in ks if k.state == "ended"], projection,
    )).items() if _shows(read, row)}
    served = tuple(dict.fromkeys((*every, *(k.graph_id for ks in kids.values() for k in ks))))
    deeds = walk.take(await read.deed_accounts(served, projection=projection))
    kid_owner = {k.graph_id: a for a, ks in kids.items() for k in ks}
    shown_rests = {a: [reached[k] for k in dict.fromkeys(keys) if k in reached
                       and _shows(read, reached[k])] for a, keys in rests.items()}
    counted = [a for a in anchors if is_situation(a)]
    if detail:
        counted += [*(row for rows in shown_rests.values() for row in rows), *closers.values()]
    counts = await _counts(read, walk, counted)
    drafts = []
    for anchor in anchors:
        key = anchor.graph_id
        own_deeds = tuple(d for d in deeds
                          if (owner.get(d.intention) or kid_owner.get(d.intention)) == key)
        own_closers = {k.graph_id: closers[k.graph_id] for k in kids[key]
                       if k.graph_id in closers}
        times = [*(_changed(row) for row in (anchor, *kids[key], *shown_rests[key],
                                              *own_closers.values())),
                 *(d.at for d in own_deeds)]
        changed = max((at for at in times if at is not None), default=now)
        if not is_open(anchor) and (end := ended_at(anchor)) is not None:
            changed = end
        address = thread_address(read.scope.unit, key)
        named = (anchor, *(k for k in kids[key] if detail or is_open_intention(k)))
        if detail:
            named += (*shown_rests[key], *own_closers.values())
        drafts.append(_Draft(
            unit=read.scope.unit, anchor=anchor, kids=tuple(kids[key]),
            rests=tuple(shown_rests[key]), closers=own_closers, deeds=own_deeds, counts=counts,
            now=now, key=ThreadKey(owed_at((anchor, *kids[key]), now),
                                   waits_on((anchor, *kids[key]), read.scope.viewer_ids),
                                   changed, address),
            names=(*(person for row in named for person in row_identities(row)),
                   *named_people(anchor)),
            rooms=() if read.from_direct_room(anchor) else read.snapshot.rooms,
            stoppable=stop_refusal(anchor, read.scope.viewer_ids) is None,
        ))
    return drafts


async def _nothing() -> ShownThread:
    raise NotVisible


async def reach_anchor(read: MemberRead, walk: Walk, anchor: str) -> GraphRow:
    """The current revision of the row an address names, with content, when it is or was the
    anchor of a thread the viewer may see; NotVisible for every other."""
    found = await read.current((anchor,))
    reached = dict(walk.take(found))
    if anchor not in reached:
        # A bound that stopped the walk to the anchor leaves it unknown, not absent.
        raise Unsettled if found.status == "partial" else NotVisible
    opened = walk.take(await read.open_rows((reached[anchor].graph_id,)))
    if len(opened) != 1 or await thread_of(read, opened[0]) is None:
        raise NotVisible
    return opened[0]


async def thread_of(read: MemberRead, row: GraphRow) -> str | None:
    """The address of the thread `row` anchors, or anchored when it ended, else None."""
    threads = await _threads_among(read, (row,))
    if threads is None:
        raise Unsettled
    if row.graph_id not in threads:
        return None
    return thread_address(read.scope.unit, row.graph_id)


async def _settled_among(read: MemberRead, rows: tuple[GraphRow, ...]) -> frozenset[str]:
    """`_threads_among` by halves, so that a row past a bound on its own costs only itself."""
    if (found := await _threads_among(read, rows)) is not None:
        return found
    if len(rows) == 1:
        return frozenset()
    half = len(rows) // 2
    return await _settled_among(read, rows[:half]) | await _settled_among(read, rows[half:])


async def _threads_among(
    read: MemberRead, rows: tuple[GraphRow, ...],
) -> frozenset[str] | None:
    """Which of `rows` anchor a thread, or anchored one when they ended; None when a bound cut."""
    shape = Walk()
    parents, resting = await _shape(read, shape, rows, content=True)
    if not shape.complete:
        return None
    return frozenset(
        row.graph_id for row in rows
        if (mine := (parents.get(row.graph_id, ()), resting.get(row.graph_id, ())))
        and (is_anchor(row, *mine) or was_anchor(row, *mine)))


async def _shape(
    read: MemberRead, walk: Walk, rows: tuple[GraphRow, ...], *, content: bool = False,
) -> tuple[dict[str, tuple[GraphRow, ...]], dict[str, tuple[GraphRow, ...]]]:
    """What each row serves, at its current revision, and the intentions resting on it."""
    if not rows:
        return {}, {}
    ids = {row.graph_id for row in rows}
    edges, endpoints = await read.edge_batch(tuple(ids), _SHAPE)
    targets: dict[str, list[str]] = {}
    sources: dict[str, list[str]] = {}
    for edge in (row.edge for row in walk.take(edges) if row.edge is not None):
        if edge.type == "serves" and edge.source in ids:
            targets.setdefault(edge.source, []).append(edge.target)
        elif edge.type == "rests_on" and edge.target in ids:
            sources.setdefault(edge.target, []).append(edge.source)
    wanted = tuple(dict.fromkeys(t for ts in targets.values() for t in ts))
    current = dict(walk.take(await read.current(wanted)))
    if content:
        keys = tuple(dict.fromkeys((*(row.graph_id for row in current.values()),
                                    *(s for ss in sources.values() for s in ss))))
        opened = {row.graph_id: row for row in walk.take(await read.open_rows(keys))}
        current = {root: opened.get(row.graph_id, row) for root, row in current.items()}
        endpoints = {**endpoints, **opened}
    parents = {key: tuple(current[t] for t in ts if t in current) for key, ts in targets.items()}
    resting = {key: tuple(endpoints[s] for s in ss if s in endpoints)
               for key, ss in sources.items()}
    return parents, resting


async def _chains(
    read: MemberRead, walk: Walk, anchors: tuple[GraphRow, ...],
) -> dict[str, tuple[str, ...]]:
    # A child serving an earlier revision still serves the matter: a revision declares its
    # own edges, so the walk reaches back over every revision the viewer may see.
    chains = {anchor.graph_id: [anchor.graph_id] for anchor in anchors}
    frontier = {anchor.replaces: anchor.graph_id for anchor in anchors if anchor.replaces}
    for _ in range(THREAD_BUDGET.revision_hops):
        if not frontier:
            break
        opened = walk.take(await read.open_rows(tuple(frontier), projection="structure"))
        following = {}
        for row in opened:
            anchor = frontier[row.graph_id]
            chains[anchor].append(row.graph_id)
            if row.replaces:
                following[row.replaces] = anchor
        frontier = following
    else:
        walk.complete = walk.complete and not frontier
    return {key: tuple(chain) for key, chain in chains.items()}


async def _closers(
    read: MemberRead, walk: Walk, ended: list[GraphRow], projection: ReadProjection,
) -> dict[str, GraphRow]:
    if not ended:
        return {}
    edges, _ = await read.edge_batch(tuple(row.graph_id for row in ended), ("closed_by",))
    by = {edge.source: edge.target for edge in (row.edge for row in walk.take(edges))
          if edge is not None and edge.type == "closed_by"}
    rows = {row.graph_id: row for row in walk.take(
        await read.open_rows(tuple(by.values()), projection=projection))}
    return {source: rows[target] for source, target in by.items() if target in rows}


async def _counts(
    read: MemberRead, walk: Walk, rows: Iterable[GraphRow],
) -> dict[str, int | None]:
    """Items since each claim, one count per viewable room; a failed count fails the read."""
    by_room: dict[str, list[GraphRow]] = {}
    for row in rows:
        if row.kind == "claim" and row.origin_room is not None and row.asserted_at is not None:
            by_room.setdefault(row.origin_room, []).append(row)
    counts: dict[str, int | None] = {}
    for room, claims in by_room.items():
        result = await read.items_since(room, tuple(c.asserted_at for c in claims
                                                    if c.asserted_at is not None))
        if result.status == "unavailable" and result.cause != "reading_room_unavailable":
            raise Unsettled
        if result.status == "partial":
            walk.complete = False
        for claim, total in zip(claims, result.values, strict=False):
            counts[claim.graph_id] = total
    return counts


def _shows(read: MemberRead, row: GraphRow) -> bool:
    """A reached row a thread may show: no pass output, and a direct room's words stay in it."""
    if row.source not in _SHOWN_SOURCES or row.deleted_source:
        return False
    return not (row.source in _RAW_WORDS and read.from_direct_room(row))


def _changed(row: GraphRow) -> datetime | None:
    """When a row last changed; an ended intention shows its end, never when it was said."""
    return ended_at(row) if _ended_intention(row) else row.asserted_at


def _at(row: GraphRow) -> datetime | None:
    return ended_at(row) if _ended_intention(row) else row.event_time or row.asserted_at


def _ended_intention(row: GraphRow) -> bool:
    return row.kind == "intention" and row.state == "ended"
