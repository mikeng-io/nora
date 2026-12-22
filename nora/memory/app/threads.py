"""Read use case for `GET /v1/graph/threads`: the matters going on in a unit, for one member.

Everything is computed from the rows and edges the member authority admits, and from
nothing else (docs/design/web/threads.md «Who sees a thread»). Access is asked when the
read opens and again before release; a change in between makes the read unavailable.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Literal, Protocol, TypeVar

from nora.domain.api import MAX_PAGE_LIMIT, Page, Read
from nora.domain.managed import CheckResult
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
from nora.memory.domain.graph import EdgeType
from nora.memory.domain.query_engine import (
    DeedAccount,
    GraphReadBudget,
    GraphReadResult,
    GraphReadTime,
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
_REASONING = frozenset({"told", "deduced", "induced", "abduced"})
_CLAIM_STATES = {"live": "current", "awaiting_weighing": "disputed", "retired": "retired",
                 "ended": "retired"}
_ENDINGS = frozenset({"achieved", "dropped", "leaked", "unknown", "ceased"})
_OUTCOMES = frozenset({"answered", "silent", "failed", "cut_off"})

T = TypeVar("T")
ThreadKind = Literal["intention", "situation"]
ThreadState = Literal["open", "settled"]
ClaimState = Literal["current", "disputed", "retired"]


class MemberGraph(Protocol):
    def open_member(
        self, unit: str, viewer: str, time: GraphReadTime, budget: GraphReadBudget,
    ) -> AbstractAsyncContextManager[MemberRead]: ...


MemberAccess = Callable[[str], Awaitable[Any]]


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
    room: str | None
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
    key: ThreadKey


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
    complete: bool = True


@dataclass
class _Walk:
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
        clock: Callable[[], datetime] = now_utc,
        read_timeout: float = DEFAULT_READ_TIMEOUT_SECONDS,
    ) -> None:
        if read_timeout <= 0:
            raise ValueError("read_timeout must be positive")
        self._graph = graph
        self._viewer_access = viewer_access
        self._room_label = room_label
        self._timeout = read_timeout
        self._guard = ReleaseGuard(source=_SOURCE, bindings=bindings, screen=screen, clock=clock)

    async def list_threads(
        self, viewer: str, *, unit: str, cursor: str | None = None, limit: int = MAX_PAGE_LIMIT,
    ) -> Read[Page[ShownThread]]:
        after = ThreadKey.from_cursor(cursor) if cursor is not None else None

        async def _work(read: MemberRead, walk: _Walk) -> tuple[list[_Draft], bool, bool]:
            candidates = tuple(row for row in walk.take(await read.anchor_candidates())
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

        async def _work(read: MemberRead, walk: _Walk) -> _Draft:
            found = await read.current((anchor,))
            reached = dict(walk.take(found))
            if anchor not in reached:
                # A bound that stopped the walk to the anchor leaves it unknown, not absent.
                raise Unsettled if found.status == "partial" else NotVisible
            opened = walk.take(await read.open_rows((reached[anchor].graph_id,)))
            if len(opened) != 1:
                raise NotVisible
            row = opened[0]
            shape = _Walk()
            parents, resting = await _shape(read, shape, (row,), content=True)
            if not shape.complete:
                raise Unsettled
            mine = parents.get(row.graph_id, ()), resting.get(row.graph_id, ())
            if not (is_anchor(row, *mine) or was_anchor(row, *mine)):
                raise NotVisible
            (draft,) = await _assemble(read, walk, (row,), self._guard.read_clock(), detail=True)
            return replace(draft, complete=walk.complete)

        shown: list[_Draft] = []

        async def _answer() -> ShownThread:
            draft, people = await self._read(viewer, unit, _work, lambda found: found.names)
            shown.append(draft)
            return self._render(draft, people, detail=True)

        return await self._guard.answer(_answer, complete=lambda: all(d.complete for d in shown))

    async def _read(
        self, viewer: str, unit: str, work: Callable[[MemberRead, _Walk], Awaitable[T]],
        names: Callable[[T], Iterable[str]],
    ) -> tuple[T, Mapping[str, ActivePerson]]:
        """Run `work` in one snapshot, then look up names and ask access again, after it."""
        time = GraphReadTime(self._guard.read_clock())
        async with asyncio.timeout(self._timeout):
            async with self._graph.open_member(unit, viewer, time, THREAD_BUDGET) as read:
                if unit not in read.snapshot.units:
                    raise NotVisible
                result = await work(read, _Walk())
            people = await self._guard.active_people(names(result))
            after = await self._viewer_access(viewer)
        if isinstance(after, CheckResult) or _access_key(after) != _access_key(read.snapshot):
            raise Unsettled
        return result, people

    def _render(
        self, draft: _Draft, people: Mapping[str, ActivePerson], *, detail: bool = False,
    ) -> ShownThread:
        anchor, kids, now = draft.anchor, draft.kids, draft.now
        # An ended intention's header is its account alone: sentence, people, ending, time.
        account = anchor.kind == "intention" and not is_open(anchor)
        rests = draft.rests if detail else ()
        return ShownThread(
            id=draft.key.address, unit=draft.unit,
            room=self._guard.room_name(anchor.origin_room, draft.rooms, self._room_label),
            kind="intention" if anchor.kind == "intention" else "situation",
            text=self._text(anchor), state="open" if is_open(anchor) else "settled",
            reasoning=None if account else _reasoning(anchor),
            asserted_at=None if account else anchor.asserted_at,
            ending=_ending(anchor), ended_at=None if is_open(anchor) else ended_at(anchor),
            items_since=draft.counts.get(anchor.graph_id),
            people=_people(anchor, people),
            next_delivery_at=due_at(anchor, now) if is_open_intention(anchor) else None,
            changed_at=draft.key.changed_at,
            rests_on=tuple(self._row(row, people, draft.counts) for row in rests),
            next=tuple(ShownNext(k.graph_id, self._text(k), _people(k, people), due_at(k, now))
                       for k in kids if is_open_intention(k)),
            happened=(
                *[ShownClosed(k.graph_id, self._text(k), _ending(k), ended_at(k), self._closer(
                    draft.closers.get(k.graph_id), people, draft.counts))
                  for k in kids if k.state == "ended"],
                *[self._deed(d) for d in draft.deeds],
            ) if detail else (),
            key=draft.key,
        )

    def _text(self, row: GraphRow) -> str | None:
        raw = _raw_text(row)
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
            part=row.part if claim else None, reasoning=_reasoning(row) if claim else None,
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
    read: MemberRead, walk: _Walk, anchors: tuple[GraphRow, ...], now: datetime, *,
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
            names=tuple(person for row in named for person in _identities(row)),
            rooms=() if read.from_direct_room(anchor) else read.snapshot.rooms,
        ))
    return drafts


async def _nothing() -> ShownThread:
    raise NotVisible


async def _shape(
    read: MemberRead, walk: _Walk, rows: tuple[GraphRow, ...], *, content: bool = False,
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
    read: MemberRead, walk: _Walk, anchors: tuple[GraphRow, ...],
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
    read: MemberRead, walk: _Walk, ended: list[GraphRow], projection: ReadProjection,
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
    read: MemberRead, walk: _Walk, rows: Iterable[GraphRow],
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


def _raw_text(row: GraphRow) -> str | None:
    image = row.image or {}
    if row.source == "messages":
        value = image.get("current_body") or image.get("body")
    elif row.source == "claim":
        content = image.get("content")
        value = content.get("text") if isinstance(content, Mapping) else content
    else:
        value = image.get("text") if row.source in ("graph_deed", "graph_exchange") else (
            image.get("content"))
    return value if isinstance(value, str) else None


def _changed(row: GraphRow) -> datetime | None:
    """When a row last changed; an ended intention shows its end, never when it was said."""
    return ended_at(row) if _ended_intention(row) else row.asserted_at


def _at(row: GraphRow) -> datetime | None:
    return ended_at(row) if _ended_intention(row) else row.event_time or row.asserted_at


def _ended_intention(row: GraphRow) -> bool:
    return row.kind == "intention" and row.state == "ended"


def _reasoning(row: GraphRow) -> str | None:
    return _known(row, "reasoning", _REASONING)


def _ending(row: GraphRow) -> str | None:
    return _known(row, "ending", _ENDINGS)


def _known(row: GraphRow, key: str, values: frozenset[str]) -> str | None:
    value = (row.image or {}).get(key)
    return value if isinstance(value, str) and value in values else None


def _identities(row: GraphRow) -> Iterable[str]:
    image = row.image or {}
    author = image.get("person_id")
    if row.source == "messages" and isinstance(author, str):
        yield author
    listed = image.get("identities")
    if row.kind in ("intention", "claim") and isinstance(listed, list | tuple):
        yield from (p for p in listed if isinstance(p, str))


def _people(row: GraphRow, people: Mapping[str, ActivePerson]) -> tuple[ActivePerson, ...]:
    found = (people[p] for p in _identities(row) if p in people)
    return tuple({person.id: person for person in found}.values())


def _access_key(snapshot: Any) -> tuple[Any, ...]:
    return (snapshot.units, snapshot.rooms, snapshot.direct_units, dict(snapshot.room_units))
