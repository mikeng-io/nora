"""Read use case for `GET /v1/graph/holdings`: Nora's claims and intentions, for one member.

A list gives each row's shape over a window of time, or every open row, and no words; the
words are read by id. Every row and line is what the member authority admits, and nothing
else (docs/design/api/contracts.md «Reading»). Access is asked when a read opens and again
before release; a change in between makes the read unavailable.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Literal

from nora.domain.api import InvalidCursorError, Page, Read
from nora.domain.identity import room_handle
from nora.domain.managed import CheckResult
from nora.domain.managed_ports import BindingStore
from nora.memory.app.api_reads import (
    DEFAULT_READ_TIMEOUT_SECONDS,
    ActivePerson,
    NotVisible,
    ReleaseGuard,
    RoomLabel,
    TextScreen,
    Unsettled,
    now_utc,
)
from nora.memory.app.member_reads import (
    MemberAccess,
    MemberGraph,
    ending,
    raw_text,
    read_twice,
    reasoning,
    row_identities,
    row_people,
)
from nora.memory.app.threads import thread_of
from nora.memory.domain.holdings import (
    LINES_PER_ROW,
    MAX_HOLDINGS_PAGE,
    HoldingCursor,
    HoldingState,
    sent_as,
    window,
)
from nora.memory.domain.member_scope import place_room
from nora.memory.domain.query_engine import (
    GraphEdge,
    GraphReadBudget,
    GraphReadResult,
    GraphRow,
)
from nora.memory.domain.query_engine import (
    MemberGraphRead as MemberRead,
)
from nora.memory.domain.threads import due_at, is_open_intention

log = logging.getLogger("nora.memory.holdings")

_SOURCE = "graph.holdings"
_PAGE = MAX_HOLDINGS_PAGE + 1
#: One read's work: a page and the one row after it, within the usual time limit. Lines are
#: admitted in pieces below `edges`, so the time limit alone bounds how many a page examines.
HOLDING_BUDGET = GraphReadBudget(
    anchors=_PAGE, candidates=_PAGE, revision_hops=8,
    edges=2 * LINES_PER_ROW * _PAGE, rows=_PAGE, seconds=5.0,
)
_CONFIDENCE = frozenset({"low", "medium", "high"})
_FORMS = frozenset({"achieve", "maintain"})

HoldingKind = Literal["claim", "intention"]


@dataclass(frozen=True)
class ShownRoom:
    id: str
    name: str | None


@dataclass(frozen=True)
class ShownLine:
    type: str
    to: str


@dataclass(frozen=True)
class ShownHolding:
    """A row's shape, and its words, thread and unit where the read gives them."""

    id: str
    kind: HoldingKind
    form: str | None
    at: datetime | None
    people: tuple[ActivePerson, ...]
    room: ShownRoom | None
    state: HoldingState
    reasoning: str | None
    confidence: str | None
    due_at: datetime | None
    ended_at: datetime | None
    ending: str | None
    lines: tuple[ShownLine, ...]
    text: str | None = None
    thread: str | None = None
    unit: str | None = None


@dataclass(frozen=True)
class _Found:
    """What one snapshot admitted: the rows, their lines and rooms, and any bound reached."""

    rows: tuple[GraphRow, ...]
    lines: Mapping[str, tuple[GraphEdge, ...]]
    rooms: Mapping[str, ShownRoom]
    now: datetime
    complete: bool = True
    more: bool = False
    threads: Mapping[str, str | None] = field(default_factory=dict)


class HoldingReads:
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

    async def list_window(
        self, viewer: str, *, unit: str, since: datetime | None = None,
        until: datetime | None = None, cursor: str | None = None, limit: int = MAX_HOLDINGS_PAGE,
    ) -> Read[Page[ShownHolding]]:
        """The shape of what the viewer may see in a window, newest first. A cursor carries
        its window; a window named beside it must be the same one."""
        after: tuple[datetime, str] | None = None
        if cursor is not None:
            place = HoldingCursor.parse(cursor, unit, opened=False)
            span = place.span
            if span is None or place.at is None or any(
                asked is not None and asked != held
                for asked, held in ((since, span.since), (until, span.until))
            ):
                raise InvalidCursorError("invalid cursor")
            after = (place.at, place.id)
        else:
            span = window(since, until, self._guard.read_clock())

        async def _work(read: MemberRead) -> _Found:
            found = await read.holdings(span, after, limit)
            return await self._found(read, found, limit)

        return await self._list(viewer, unit, _work, "at desc,id", lambda row: HoldingCursor(
            unit, span, row.event_time, row.graph_id))

    async def list_open(
        self, viewer: str, *, unit: str, cursor: str | None = None,
        limit: int = MAX_HOLDINGS_PAGE,
    ) -> Read[Page[ShownHolding]]:
        """Every open intention and open situation the viewer may see, however old, by id."""
        after = HoldingCursor.parse(cursor, unit, opened=True).id if cursor is not None else None

        async def _work(read: MemberRead) -> _Found:
            return await self._found(read, await read.open_holdings(after, limit), limit)

        return await self._list(viewer, unit, _work, "id", lambda row: HoldingCursor(
            unit, None, None, row.graph_id))

    async def list_words(
        self, viewer: str, *, unit: str, ids: tuple[str, ...],
    ) -> Read[Page[ShownHolding]]:
        """The shape and words of each of `ids` the viewer may see; one asked alone and not
        seen is nothing found, whether absent, malformed or not theirs."""

        async def _work(read: MemberRead) -> _Found:
            opened = await read.open_rows(ids)
            if opened.status == "unavailable":
                raise Unsettled
            rows = _sendable(opened.values)
            if not rows and len(ids) == 1:
                raise NotVisible
            return await self._found(read, GraphReadResult(opened.status, rows, opened.stop),
                                     len(ids))

        async def _answer() -> Page[ShownHolding]:
            found, people = await self._read(viewer, unit, _work)
            return Page(items=self._render(found, people, words=True), order="ids",
                        complete=found.complete)

        return await self._guard.answer(_answer)

    async def get_holding(self, viewer: str, *, holding_id: str) -> Read[ShownHolding]:
        """One row's shape, words and thread, found in whichever unit the viewer may read. An id
        is one row in one unit, so a unit that could not be read leaves the answer unavailable
        only when no other unit holds it."""
        shown: list[_Found] = []

        async def _work(read: MemberRead) -> _Found:
            opened = await read.open_rows((holding_id,))
            if opened.status != "ok":
                raise Unsettled
            rows = _sendable(opened.values)
            if not rows:
                raise NotVisible
            found = await self._found(read, GraphReadResult("ok", rows), 1)
            return _Found(found.rows, found.lines, found.rooms, found.now, found.complete,
                          threads={rows[0].graph_id: await thread_of(read, rows[0])})

        async def _answer() -> ShownHolding:
            access = await self._viewer_access(viewer)
            if isinstance(access, CheckResult):
                raise Unsettled
            unread = False
            for unit in sorted(access.units):
                try:
                    found, people = await self._read(viewer, unit, _work)
                except NotVisible:
                    continue
                except Exception as exc:  # noqa: BLE001 — not read is unknown, never absent
                    log.error("%s one unit not read: error=%s", _SOURCE, type(exc).__name__)
                    unread = True
                    continue
                shown.append(found)
                return replace(self._render(found, people, words=True)[0], unit=unit)
            raise Unsettled if unread else NotVisible

        return await self._guard.answer(_answer, complete=lambda: all(f.complete for f in shown))

    async def _list(
        self, viewer: str, unit: str, work: Callable[[MemberRead], Awaitable[_Found]], order: str,
        place: Callable[[GraphRow], HoldingCursor],
    ) -> Read[Page[ShownHolding]]:
        async def _answer() -> Page[ShownHolding]:
            found, people = await self._read(viewer, unit, work)
            last = found.rows[-1] if found.rows else None
            follows = last is not None and (found.more or not found.complete)
            return Page(items=self._render(found, people), order=order, complete=found.complete,
                        next_cursor=place(last).token() if follows and last else None)

        return await self._guard.answer(_answer)

    async def _read(
        self, viewer: str, unit: str, work: Callable[[MemberRead], Awaitable[_Found]],
    ) -> tuple[_Found, Mapping[str, ActivePerson]]:
        return await read_twice(
            self._graph, self._guard, self._viewer_access, self._timeout, HOLDING_BUDGET,
            viewer, unit, work,
            lambda found: (p for row in found.rows for p in row_identities(row)),
        )

    async def _found(
        self, read: MemberRead, result: GraphReadResult[GraphRow], limit: int,
    ) -> _Found:
        """The page's rows, the lines leaving them and the rooms they name, in one snapshot."""
        if result.status == "unavailable":
            raise Unsettled
        rows = result.values[:limit]
        lines = await read.holding_lines(tuple(row.graph_id for row in rows))
        if lines.status == "unavailable":
            raise Unsettled
        by_row: dict[str, list[GraphEdge]] = {}
        for edge in lines.values:
            by_row.setdefault(edge.source, []).append(edge)
        return _Found(
            rows=rows, lines={key: tuple(edges) for key, edges in by_row.items()},
            rooms=self._rooms(read, rows), now=self._guard.read_clock(),
            complete=result.status == "ok" and lines.status == "ok",
            more=len(result.values) > limit,
        )

    def _rooms(self, read: MemberRead, rows: Iterable[GraphRow]) -> dict[str, ShownRoom]:
        # Only a shared room the viewer may view now is named, under the rooms list's id.
        rooms: dict[str, ShownRoom] = {}
        for ref in {row.origin_room for row in rows if row.origin_room}:
            place = place_room(read.scope, ref)
            if place is None or place[1] is not None or place[0] not in read.scope.rooms:
                continue
            name = self._guard.room_name(ref, read.snapshot.rooms, self._room_label)
            rooms[ref] = ShownRoom(room_handle(place[0]), name)
        return rooms

    def _render(
        self, found: _Found, people: Mapping[str, ActivePerson], *, words: bool = False,
    ) -> tuple[ShownHolding, ...]:
        shown = []
        for row in found.rows:
            sent = sent_as(row)
            if sent is None:
                continue
            image = row.image or {}
            claim = row.kind == "claim"
            form = row.part if claim else image.get("form")
            confidence = image.get("confidence") if claim else None
            text = raw_text(row) if words else None
            shown.append(ShownHolding(
                id=row.graph_id, kind="claim" if claim else "intention",
                form=form if isinstance(form, str) and (claim or form in _FORMS) else None,
                at=row.event_time, people=row_people(row, people),
                room=found.rooms.get(row.origin_room or ""), state=sent.state,
                reasoning=reasoning(row),
                confidence=confidence if isinstance(confidence, str)
                and confidence in _CONFIDENCE else None,
                due_at=due_at(row, found.now) if is_open_intention(row) else None,
                ended_at=sent.ended_at, ending=ending(row),
                lines=tuple(ShownLine(edge.type, edge.target)
                            for edge in found.lines.get(row.graph_id, ())),
                text=self._guard.safe_text(text) if text else None,
                thread=found.threads.get(row.graph_id),
            ))
        return tuple(shown)


def _sendable(rows: Iterable[GraphRow]) -> tuple[GraphRow, ...]:
    return tuple(row for row in rows if sent_as(row) is not None)
