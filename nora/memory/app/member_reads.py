"""What every read under the member authority shares: one snapshot, access asked again after
it, and the row's own sentence, people, reasoning and ending as a read may show them."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import Any, Protocol, TypeVar

from nora.domain.managed import CheckResult
from nora.memory.app.api_reads import ActivePerson, NotVisible, ReleaseGuard, Unsettled
from nora.memory.domain.graph import EdgeType
from nora.memory.domain.query_engine import (
    GraphEdge,
    GraphReadBudget,
    GraphReadResult,
    GraphReadTime,
    GraphRow,
)
from nora.memory.domain.query_engine import (
    MemberGraphRead as MemberRead,
)

T = TypeVar("T")

NORA = "nora"

_REASONING = frozenset({"told", "deduced", "induced", "abduced"})
_ENDINGS = frozenset({"achieved", "dropped", "leaked", "unknown", "ceased"})


class MemberGraph(Protocol):
    def open_member(
        self, unit: str, viewer: str, time: GraphReadTime, budget: GraphReadBudget, *,
        outside: bool = False, words: str | None = None,
    ) -> AbstractAsyncContextManager[MemberRead]: ...


@dataclass(frozen=True)
class OutsideGraph:
    """The graph for an MCP client of a person: each read is minted as one that leaves Nora."""

    graph: MemberGraph

    def open_member(
        self, unit: str, viewer: str, time: GraphReadTime, budget: GraphReadBudget, *,
        outside: bool = True, words: str | None = None,
    ) -> AbstractAsyncContextManager[MemberRead]:
        # Only a search names words, so nothing else need know of them.
        asked: dict[str, Any] = {} if words is None else {"words": words}
        return self.graph.open_member(unit, viewer, time, budget, outside=True, **asked)


MemberAccess = Callable[[str], Awaitable[Any]]


@dataclass
class Walk:
    """What one read reached, and whether any bound stopped it."""

    complete: bool = True
    #: Whether something was not read that should have been, which a bound alone never says.
    unread: bool = False
    #: The links read so far by id, the rows at their ends, and for which rows all links of a type
    #: were read, so that no step of one read asks for them again.
    links: dict[str, GraphEdge] = field(default_factory=dict)
    ends: dict[str, GraphRow] = field(default_factory=dict)
    linked: dict[str, frozenset[EdgeType]] = field(default_factory=dict)

    def take(self, result: GraphReadResult[T]) -> tuple[T, ...]:
        if result.status == "unavailable" and not result.rows_withheld:
            raise Unsettled
        if not result.whole:
            self.complete = False
        self.unread = self.unread or result.cause is not None
        return result.values


async def read_twice(
    graph: MemberGraph, guard: ReleaseGuard, viewer_access: MemberAccess, seconds: float,
    budget: GraphReadBudget, viewer: str, unit: str,
    work: Callable[[MemberRead], Awaitable[T]], names: Callable[[T], Iterable[str]],
    also: Callable[[T, Mapping[str, ActivePerson]], Awaitable[None]] | None = None,
    search: str | None = None,
) -> tuple[T, Mapping[str, ActivePerson]]:
    """Run `work` in one snapshot, then look up names, do what `also` does with both, and ask
    access again, after all of it; access that changed in between makes the read unavailable.
    `search` are the words `work` looks for."""
    asked: dict[str, Any] = {} if search is None else {"words": search}
    time = GraphReadTime(guard.read_clock())
    async with asyncio.timeout(None) as limit:
        async with graph.open_member(unit, viewer, time, budget, **asked) as read:
            # From here: until it opened, the read waited its turn or within its own budget.
            limit.reschedule(asyncio.get_running_loop().time() + seconds)
            if unit not in read.snapshot.units:
                raise NotVisible
            result = await work(read)
        people = await guard.active_people(names(result))
        if also is not None:
            await also(result, people)
        after = await viewer_access(viewer)
    if isinstance(after, CheckResult) or access_key(after) != access_key(read.snapshot):
        raise Unsettled
    return result, people


def access_key(snapshot: Any) -> tuple[Any, ...]:
    return (snapshot.units, snapshot.rooms, snapshot.direct_units, dict(snapshot.room_units))


def raw_text(row: GraphRow) -> str | None:
    """A row's words as stored: what was said, or Nora's own sentence."""
    image = row.image or {}
    if row.source == "messages":
        if image.get("edit_withheld"):
            return None  # The latest edit could not be applied: its words fail closed.
        value = image["current_body"] if "current_body" in image else image.get("body")
    elif row.source == "claim":
        content = image.get("content")
        value = content.get("text") if isinstance(content, Mapping) else content
    else:
        value = image.get("text") if row.source in ("graph_deed", "graph_exchange") else (
            image.get("description" if row.source == "media_item" else "content"))
    return value if isinstance(value, str) else None


@dataclass(frozen=True, slots=True)
class ClaimNames:
    """What a claim is called and says at a glance, beside its text."""

    title: str | None = None
    summary: str | None = None
    attribute: str | None = None
    value: str | None = None


def claim_names(
    row: GraphRow, text: str | None, safe: Callable[[str], str | None],
) -> ClaimNames:
    """A claim's parts, shown only where its text is; none of any other row."""
    if row.kind != "claim" or text is None:
        return ClaimNames()
    image = row.image or {}

    def shown(name: str) -> str | None:
        said = image.get(name)
        return safe(said) if isinstance(said, str) and said else None

    attribute, value = image.get("attribute"), shown("value")
    stated = value is not None and isinstance(attribute, str)
    return ClaimNames(shown("title"), shown("summary"), attribute if stated else None,
                      value if stated else None)


def row_identities(row: GraphRow) -> Iterable[str]:
    """Who a row names: a message's author, and whom a claim or an intention concerns."""
    image = row.image or {}
    author = image.get("person_id")
    if row.source == "messages" and isinstance(author, str):
        yield author
    listed = image.get("identities")
    if row.kind in ("intention", "claim") and isinstance(listed, list | tuple):
        yield from (p for p in listed if isinstance(p, str))


def row_people(row: GraphRow, people: Mapping[str, ActivePerson]) -> tuple[ActivePerson, ...]:
    found = (people[p] for p in row_identities(row) if p in people)
    return tuple({person.id: person for person in found}.values())


def owed_to(row: GraphRow, people: Mapping[str, ActivePerson]) -> str | None:
    """Whom an intention is owed to: a person's id or `nora`; None when they cannot be named."""
    raw = _owed(row)
    return raw if raw == NORA else people[raw].id if raw in people else None


def _owed(row: GraphRow) -> str:
    raw = (row.image or {}).get("owed_to") if row.kind == "intention" else None
    return raw if isinstance(raw, str) else ""


def named_people(row: GraphRow) -> Iterable[str]:
    """Everyone a row's shape names: `row_identities`, and whom an intention is owed to."""
    yield from row_identities(row)
    if (raw := _owed(row)) and raw != NORA:
        yield raw


def reasoning(row: GraphRow) -> str | None:
    return _known(row, "reasoning", _REASONING)


def ending(row: GraphRow) -> str | None:
    return _known(row, "ending", _ENDINGS)


def _known(row: GraphRow, key: str, values: frozenset[str]) -> str | None:
    value = (row.image or {}).get(key)
    return value if isinstance(value, str) and value in values else None
