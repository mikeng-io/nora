"""What the rows of a unit's threads hang on: what each serves, rests on and hangs under, as far
as the viewer may see it. The rules over that are `nora.memory.domain.threads`."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

from nora.memory.app.member_reads import Walk
from nora.memory.domain.graph import EdgeType
from nora.memory.domain.query_engine import REVISIONS_FOLLOWED, GraphEdge, GraphRow
from nora.memory.domain.query_engine import MemberGraphRead as MemberRead
from nora.memory.domain.threads import (
    is_anchor,
    is_listed,
    is_open_matter,
    is_situation,
    matters_over,
    was_anchor,
)

_SHAPE: tuple[EdgeType, ...] = ("serves", "rests_on", "draws_on")
#: So many rows' links are read at once, so that one cap holds for a few rows and not for all.
_LINKED = 50

Rows = tuple[GraphRow, ...]


@dataclass(frozen=True, slots=True)
class Shape:
    zone: ZoneInfo
    #: What each intention serves and the situations it rests on, at their current revision.
    parents: Mapping[str, Rows] = field(default_factory=dict)
    behind: Mapping[str, Rows] = field(default_factory=dict)
    #: The intentions that rest on each situation.
    resting: Mapping[str, Rows] = field(default_factory=dict)
    #: The situations each situation hangs under, less those that hang under another themselves.
    above: Mapping[str, Rows] = field(default_factory=dict)
    #: What hangs under each situation, of the rows in hand.
    parts: Mapping[str, Rows] = field(default_factory=dict)

    def anchors(self, row: GraphRow, now: datetime) -> bool:
        """Whether the row is, or was when it ended, a thread that its address reaches."""
        key = row.graph_id
        return (is_anchor(row, self.parents.get(key, ()), self.resting.get(key, ()), now, self.zone)
                or was_anchor(row, self.parents.get(key, ())))

    def listed(self, row: GraphRow, now: datetime) -> bool:
        """Whether it is a thread of its own and no part of another."""
        key = row.graph_id
        return self.anchors(row, now) and is_listed(
            row, self.behind.get(key, ()), self.above.get(key, ()), self.resting, self.parts, now,
            self.zone)

    def inside(self, row: GraphRow, now: datetime) -> Rows:
        """The matters that go on and that it is a step or a part of."""
        key = row.graph_id
        return matters_over(
            row, (*self.behind.get(key, ()), *self.above.get(key, ())), self.resting, self.parts,
            now, self.zone)


async def with_matters(
    read: MemberRead, walk: Walk, rows: Rows, now: datetime, room: str | None,
) -> tuple[Rows, Shape]:
    """`rows` with the matters they are inside of, two links up: a step of a part of a matter.
    With `room`, a room's key, only the matters of that room."""
    shape = await shape_of(read, walk, rows, now)
    for _ in range(2):
        known = {row.graph_id for row in rows}
        over = {
            matter.graph_id: matter for row in rows for matter in shape.inside(row, now)
            if matter.graph_id not in known and (
                room is None or read.scope.known.get(matter.origin_room or "") == room)}
        if not over:
            break
        rows = (*rows, *over.values())
        shape = await shape_of(read, walk, rows, now)
    return rows, shape


async def linked(
    read: MemberRead, walk: Walk, ids: Collection[str], types: tuple[EdgeType, ...],
) -> tuple[list[GraphEdge], dict[str, GraphRow]]:
    """The links of these types that touch any of `ids`, and the rows at their ends."""
    keys, wanted = frozenset(ids), frozenset(types)
    unread = tuple(key for key in dict.fromkeys(ids)
                   if not wanted <= walk.linked.get(key, frozenset()))
    for at in range(0, len(unread), _LINKED):
        batch = unread[at:at + _LINKED]
        rows, found = await read.edge_batch(batch, types)
        walk.links |= {row.graph_id: row.edge for row in walk.take(rows) if row.edge is not None}
        walk.ends |= found
        if rows.whole:
            walk.linked |= {key: walk.linked.get(key, frozenset()) | wanted for key in batch}
    links = [link for _, link in sorted(walk.links.items()) if link.type in wanted
             and (link.source in keys or link.target in keys)]
    return list(dict.fromkeys(links)), {
        key: walk.ends[key] for link in links for key in (link.source, link.target)
        if key in walk.ends}


async def shape_of(
    read: MemberRead, walk: Walk, rows: Sequence[GraphRow], now: datetime, *,
    content: bool = False,
) -> Shape:
    """How `rows`, opened with their content, hang together. `content` also opens the intentions
    around them, which tell when one ended."""
    if not rows:
        return Shape(read.zone)
    known = {row.graph_id: row for row in rows}
    links, ends = await linked(read, walk, known, _SHAPE)
    held: dict[str, list[str]] = {}
    for link in links:
        if link.type == "rests_on" and link.target in known:
            held.setdefault(link.target, []).append(link.source)
    current = await _current(
        read, walk, {link.target for link in links if link.source in known}, known, content)
    around = {s: ends[s] for ss in held.values() for s in ss if s in ends}
    if content:
        around |= {row.graph_id: row for row in walk.take(await read.open_rows(tuple(around)))}

    def ups(kind: EdgeType) -> dict[str, Rows]:
        return _targets((link for link in links if link.source in known), kind, current)

    behind, above = ups("rests_on"), ups("draws_on")
    # An intention may rest on an earlier version of the matter in hand.
    for source, matters in behind.items():
        around[source] = known[source]
        for matter in matters:
            held.setdefault(matter.graph_id, []).append(source)
    resting = {key: tuple(around[s] for s in dict.fromkeys(ss) if s in around)
               for key, ss in held.items()}
    under = {row.graph_id: row for rows in above.values() for row in rows}
    # One step deep: what itself hangs under an open matter holds nothing.
    tops, _ = await linked(read, walk, under, ("draws_on",)) if under else ([], {})
    higher = _targets(
        (link for link in tops if link.source in under), "draws_on", await _current(
            read, walk, {link.target for link in tops if link.source in under}, known, False))
    nested = {key for key, matters in higher.items() if any(
        matter.graph_id != key
        and is_open_matter(matter, resting.get(matter.graph_id, ()), now, read.zone)
        for matter in matters)}
    parts: dict[str, Rows] = {}
    for source, matters in above.items():
        for matter in matters:
            parts[matter.graph_id] = (*parts.get(matter.graph_id, ()), known[source])
    return Shape(
        read.zone, parts=parts, parents=ups("serves"), behind=behind, resting=resting,
        above={key: tuple(row for row in rows if row.graph_id not in nested | {key})
               for key, rows in above.items()})


async def _current(
    read: MemberRead, walk: Walk, ids: Collection[str], known: Mapping[str, GraphRow],
    content: bool,
) -> dict[str, GraphRow]:
    # What a situation asks of people is content, so those are opened; an intention only with
    # `content`.
    if not ids:
        return {}
    heads = dict(walk.take(await read.current(tuple(sorted(ids)))))
    closed = {row.graph_id for row in heads.values()
              if row.graph_id not in known
              and (is_situation(row) or (content and row.kind == "intention"))}
    opened = {row.graph_id: row for row in walk.take(
        await read.open_rows(tuple(sorted(closed))))} if closed else {}
    return {asked: known.get(row.graph_id) or opened.get(row.graph_id, row)
            for asked, row in heads.items()}


def _targets(
    links: Iterable[GraphEdge], kind: EdgeType, current: Mapping[str, GraphRow],
) -> dict[str, Rows]:
    found: dict[str, dict[str, GraphRow]] = {}
    for link in links:
        if link.type == kind and (row := current.get(link.target)) is not None:
            found.setdefault(link.source, {})[row.graph_id] = row
    return {source: tuple(rows.values()) for source, rows in found.items()}


async def chains_of(
    read: MemberRead, walk: Walk, anchors: tuple[GraphRow, ...],
) -> dict[str, tuple[str, ...]]:
    # A child serving an earlier revision still serves the matter: a revision declares its
    # own edges, so the walk reaches back over every revision the viewer may see.
    chains = {anchor.graph_id: [anchor.graph_id] for anchor in anchors}
    frontier = {anchor.replaces: anchor.graph_id for anchor in anchors if anchor.replaces}
    for hop in range(REVISIONS_FOLLOWED + 1):
        if not frontier:
            break
        opened = walk.take(await read.open_rows(tuple(frontier), projection="structure"))
        if hop == REVISIONS_FOLLOWED:
            # Only one the viewer may see is missing; of any other nothing is told.
            walk.complete = walk.complete and not opened
            break
        following = {}
        for row in opened:
            anchor = frontier[row.graph_id]
            chains[anchor].append(row.graph_id)
            if row.replaces:
                following[row.replaces] = anchor
        frontier = following
    return {key: tuple(chain) for key, chain in chains.items()}
