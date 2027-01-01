"""How a query finds its rows: from words and from rows named by id, and out along their links, the
nearest first (cognition/retrieval.md «The walk»). Each row comes with the way that led to it, and
the query says at which bound it stopped and what it could not read."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Literal

from nora.memory.app.api_reads import Unsettled
from nora.memory.app.retrieval import fused
from nora.memory.domain.query_engine import (
    GraphEdge,
    GraphReadResult,
    GraphRow,
    MemberGraphRead,
)
from nora.memory.domain.retrieval import Candidates

Way = tuple[GraphEdge, ...]
#: Where a query stops though there may be more: the rows it may give, the newest part of a unit
#: too large to search whole, the links it follows of one row, and the lines it gives of one.
Limit = Literal["rows", "search", "links", "lines"]
#: What a query can fail to read and still answer.
Unread = Literal["words", "meaning", "walk", "access"]


@dataclass
class Reached:
    """The rows a query found, each with the way to it, and why there may be more."""

    places: int
    ways: dict[str, Way] = field(default_factory=dict)
    derived: set[str] = field(default_factory=set)
    limits: dict[Limit, None] = field(default_factory=dict)
    unread: dict[Unread, None] = field(default_factory=dict)

    def take(self, row: GraphRow, way: Way) -> bool:
        """Give `row` a place, unless it has one; False where none is left."""
        if row.graph_id in self.ways:
            return True
        if len(self.ways) == self.places:
            self.limits["rows"] = None
            return False
        self.ways[row.graph_id] = way
        if row.kind != "item":
            self.derived.add(row.graph_id)
        return True

    def in_order(self) -> tuple[str, ...]:
        """What was worked out before what it rests on, and of each the nearest first."""
        return tuple(sorted(self.ways, key=lambda key: (
            key not in self.derived, len(self.ways[key]))))

    def settled(
        self, result: GraphReadResult, what: Unread, limit: Limit,
    ) -> GraphReadResult:
        """`result`, once it is noted what it lacks. Where nobody could say what may be shown,
        there is no answer at all."""
        if result.status == "unavailable":
            raise Unsettled
        if result.cause is not None:
            self.unread[what] = None
        if result.stop is not None:
            self.limits[limit] = None
        return result


async def find(
    read: MemberGraphRead, *, words: str | None, meaning: list[float] | None,
    ids: tuple[str, ...], places: int,
) -> Reached:
    """From `ids` and from what `words` and their `meaning` find, out along the links."""
    reached = Reached(places)
    named = reached.settled(await read.current_found(ids), "walk", "links").values if ids else ()
    found = await _searched(read, reached, words, meaning) if words else ()
    # What is found leaves half the free places for what links lead to, and gets those left over.
    half = (max(0, places - len(named)) + 1) // 2
    for seeds in ((*named, *found[:half]), found[half:]):
        await _walk(read, reached, seeds)
    if read.left_out is not None:
        reached.unread["access"] = None
    return reached


async def _searched(
    read: MemberGraphRead, reached: Reached, words: str, meaning: list[float] | None,
) -> tuple[GraphRow, ...]:
    # One more than there are places tells that there are others.
    places = reached.places + 1
    searches = [reached.settled(await read.by_words(words, places), "words", "search").values]
    if meaning is not None:
        searches.append(reached.settled(
            await read.by_meaning(words, meaning, places), "meaning", "search").values)
    rows = {row.graph_id: row for found in searches for row in found}
    order = fused(*(Candidates(tuple(row.graph_id for row in found)) for found in searches))
    return tuple(rows[key] for key in order.ids)


async def _walk(read: MemberGraphRead, reached: Reached, seeds: Iterable[GraphRow]) -> None:
    """Every row that links lead to from `seeds`, a step at a time, while there are places."""
    frontier = []
    for row in seeds:
        new = row.graph_id not in reached.ways
        if not reached.take(row, ()):
            return
        if new:
            frontier.append(row.graph_id)
    while frontier:
        steps = reached.settled(await read.around(
            tuple(frontier), reached.ways.keys(), reached.places - len(reached.ways),
        ), "walk", "links").values
        frontier = []
        for step in steps:
            new = step.row.graph_id not in reached.ways
            if not reached.take(step.row, (*reached.ways[step.start], step.edge)):
                return
            if new:
                frontier.append(step.row.graph_id)
