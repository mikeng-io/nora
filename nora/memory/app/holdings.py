"""Read use case for `GET /v1/graph/holdings`: what happened, what was counted, her claims and
intentions, for one member. A list gives shapes and no words; words are read by id, and a direct
room's stay in it. Every row and line is what the member authority admits (contracts.md
«Reading»); access asked again before release, and a change makes the read unavailable.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Literal

from nora.domain.api import InvalidCursorError, NamedRoom, Page, Read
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
    in_turns,
    now_utc,
)
from nora.memory.app.member_reads import (
    NORA,
    ClaimNames,
    MemberAccess,
    MemberGraph,
    claim_names,
    ending,
    named_people,
    owed_to,
    raw_text,
    read_twice,
    reasoning,
    row_people,
)
from nora.memory.app.threads import thread_of
from nora.memory.domain.holdings import (
    FORMS,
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
#: `by` for what Nora said or did herself, and for a person who can no longer be named.
UNNAMED = "unnamed"
#: Rows whose message is asked whether it is Nora's and stands removed, by its native id.
_OF_MESSAGE = {"messages": "id", "media_item": "message_id", "message_edit": "message_id"}
#: The items that give words by id. An exchange gives none: its lines name its messages,
#: each read by id under every present rule.
_WORDED = frozenset({"messages", "media_item"})

HoldingKind = Literal["item", "aggregate", "claim", "intention"]
#: What `text` holds: the words, words not sent in this answer, words that stay in a direct
#: room, or no words to give.
Words = Literal["sent", "not_sent", "direct_room", "none"]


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
    by: str | None
    people: tuple[ActivePerson, ...]
    room: NamedRoom | None
    state: HoldingState | None
    reasoning: str | None
    confidence: str | None
    due_at: datetime | None
    ended_at: datetime | None
    ending: str | None
    lines: tuple[ShownLine, ...]
    words: Words = "not_sent"
    text: str | None = None
    #: A claim's parts, given wherever its words are.
    names: ClaimNames = field(default_factory=ClaimNames)
    thread: str | None = None
    unit: str | None = None
    #: Whom an intention is owed to: a person's id or `nora`.
    owed_to: str | None = None


@dataclass(frozen=True)
class _Found:
    """What one snapshot admitted: the rows, their lines and rooms, and any bound reached."""

    rows: tuple[GraphRow, ...]
    lines: Mapping[str, tuple[GraphEdge, ...]]
    rooms: Mapping[str, NamedRoom]
    now: datetime
    complete: bool = True
    more: bool = False
    #: The walk spent its bound before its end, or an id asked for was not read.
    stopped: bool = False
    threads: Mapping[str, str | None] = field(default_factory=dict)
    #: Of each message the rows name: whether it is Nora's, and whether it stands removed.
    messages: Mapping[int, tuple[bool, bool]] = field(default_factory=dict)
    #: The rows said in a direct room: their holder's, whose words stay in it.
    direct: frozenset[str] = frozenset()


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
            opened = _sendable(await read.open_rows(ids))
            if not opened.values and len(ids) == 1:
                raise Unsettled if opened.rows_withheld else NotVisible
            return await self._found(read, opened, len(ids))

        async def _answer() -> Page[ShownHolding]:
            found, shown = await self._read(viewer, unit, _work, words=True)
            return Page(items=shown, order="ids",
                        complete=found.complete and not found.stopped)

        return await self._guard.answer(_answer)

    async def current_words(
        self, viewer: str, *, unit: str, ids: tuple[str, ...],
    ) -> Read[Mapping[str, ShownHolding]]:
        """The words of the current revision of each of `ids` the viewer may see, by the id
        asked, so that a row revised since still answers to the id it had. It is incomplete when
        a bound left one of them out, and only that one is missing."""
        heads: dict[str, str] = {}
        read_so: list[_Found] = []

        async def _work(read: MemberRead) -> _Found:
            reached = await read.current(ids)
            if reached.status == "unavailable":
                raise Unsettled
            heads.update((key, row.graph_id) for key, row in reached.values)
            opened = _sendable(await read.open_rows(tuple(dict.fromkeys(heads.values()))))
            if opened.status == "ok" and reached.status == "partial":
                opened = replace(opened, status="partial", stop=reached.stop)
            return await self._found(read, opened, len(ids))

        async def _answer() -> Mapping[str, ShownHolding]:
            found, rows = await self._read(viewer, unit, _work, words=True)
            read_so.append(found)
            shown = {row.id: row for row in rows}
            return {key: shown[head] for key, head in heads.items() if head in shown}

        return await self._guard.answer(
            _answer, complete=lambda: not any(found.stopped for found in read_so))

    async def get_holding(self, viewer: str, *, holding_id: str) -> Read[ShownHolding]:
        """One row's shape, words and thread, found in whichever unit the viewer may read. An id
        is one row in one unit, so a unit that could not be read leaves the answer unavailable
        only when no other unit holds it."""
        shown: list[_Found] = []

        async def _work(read: MemberRead) -> _Found:
            opened = _sendable(await read.open_rows((holding_id,)))
            if opened.status != "ok":
                raise Unsettled
            if not (rows := opened.values):
                raise NotVisible
            found = await self._found(read, opened, 1)
            # Only a claim or an intention anchors a thread.
            thread = (await thread_of(read, rows[0], self._guard.read_clock())
                      if rows[0].kind in ("claim", "intention") else None)
            return replace(found, threads={rows[0].graph_id: thread})

        async def _answer() -> ShownHolding:
            access = await self._viewer_access(viewer)
            if isinstance(access, CheckResult):
                raise Unsettled
            unread = False
            for unit in sorted(access.units):
                try:
                    found, rows = await self._read(viewer, unit, _work, words=True)
                except NotVisible:
                    continue
                except Exception as exc:  # noqa: BLE001 — not read is unknown, never absent
                    log.error("%s one unit not read: error=%s", _SOURCE, type(exc).__name__)
                    unread = True
                    continue
                shown.append(found)
                return replace(rows[0], unit=unit)
            raise Unsettled if unread else NotVisible

        return await self._guard.answer(_answer, complete=lambda: all(f.complete for f in shown))

    async def _list(
        self, viewer: str, unit: str, work: Callable[[MemberRead], Awaitable[_Found]], order: str,
        place: Callable[[GraphRow], HoldingCursor],
    ) -> Read[Page[ShownHolding]]:
        async def _answer() -> Page[ShownHolding]:
            found, shown = await self._read(viewer, unit, work)
            last = found.rows[-1] if found.rows else None
            follows = last is not None and (
                found.more or found.stopped or not found.complete)
            # A walk that stopped is not a gap where the cursor goes on from its last row.
            return Page(items=shown, order=order,
                        complete=found.complete and not (found.stopped and last is None),
                        next_cursor=place(last).token() if follows and last else None)

        return await self._guard.answer(_answer)

    async def _read(
        self, viewer: str, unit: str, work: Callable[[MemberRead], Awaitable[_Found]],
        *, words: bool = False,
    ) -> tuple[_Found, tuple[ShownHolding, ...]]:
        shown: list[ShownHolding] = []

        async def _show(found: _Found, people: Mapping[str, ActivePerson]) -> None:
            shown.extend(row for row in await in_turns(found.rows, lambda row: self._render(
                row, found, people, words=words)) if row is not None)

        found, _ = await read_twice(
            self._graph, self._guard, self._viewer_access, self._timeout, HOLDING_BUDGET,
            viewer, unit, work,
            lambda found: (p for row in found.rows for p in _identities(row, found.messages)),
            _show,
        )
        return found, tuple(shown)

    async def _found(
        self, read: MemberRead, result: GraphReadResult[GraphRow], limit: int,
    ) -> _Found:
        """The page's rows, the lines leaving them and the rooms they name, in one snapshot."""
        if result.status == "unavailable" and not result.rows_withheld:
            raise Unsettled
        rows = result.values[:limit]
        lines = await read.holding_lines(tuple(row.graph_id for row in rows))
        if lines.status == "unavailable" and not lines.rows_withheld:
            raise Unsettled
        by_row: dict[str, list[GraphEdge]] = {}
        for edge in lines.values:
            by_row.setdefault(edge.source, []).append(edge)
        natives = tuple(dict.fromkeys(
            key for row in rows if isinstance(key := _native(row), int)))
        messages = await read.holding_messages(natives) if natives else None
        if messages is not None and messages.status != "ok":
            raise Unsettled
        return _Found(
            rows=rows, lines={key: tuple(edges) for key, edges in by_row.items()},
            rooms=self._rooms(read, rows), now=self._guard.read_clock(),
            complete=lines.status == "ok" and not result.rows_withheld,
            more=len(result.values) > limit, stopped=result.status != "ok",
            messages={key: (nora, gone) for key, nora, gone in
                      (messages.values if messages else ())},
            direct=frozenset(row.graph_id for row in rows if read.from_direct_room(row)),
        )

    def _rooms(self, read: MemberRead, rows: Iterable[GraphRow]) -> dict[str, NamedRoom]:
        # Only a shared room the viewer may view now is named, under the rooms list's id.
        rooms: dict[str, NamedRoom] = {}
        for ref in {row.origin_room for row in rows if row.origin_room}:
            place = place_room(read.scope, ref)
            if place is None or place[1] is not None or place[0] not in read.scope.rooms:
                continue
            named = self._guard.room(ref, read.snapshot.rooms, self._room_label)
            rooms[ref] = NamedRoom(room_handle(place[0]), named.name if named else None)
        return rooms

    def _render(
        self, row: GraphRow, found: _Found, people: Mapping[str, ActivePerson], *, words: bool,
    ) -> ShownHolding | None:
        sent = sent_as(row)
        if sent is None:
            return None
        image = row.image or {}
        claim = row.kind == "claim"
        form = FORMS.get(row.source) if row.kind in ("item", "aggregate") else (
            row.part if claim else image.get("form"))
        confidence = image.get("confidence") if claim else None
        text, said = self._words(row, found) if words else (None, "not_sent")
        return ShownHolding(
            id=row.graph_id, kind=row.kind,  # type: ignore[arg-type]
            form=form if isinstance(form, str) and (
                row.kind != "intention" or form in _FORMS) else None,
            at=row.event_time, by=_by(_author(row, found.messages), people),
            people=_people(row, found.messages, people),
            room=found.rooms.get(row.origin_room or ""), state=sent.state,
            reasoning=reasoning(row),
            confidence=confidence if isinstance(confidence, str)
            and confidence in _CONFIDENCE else None,
            due_at=due_at(row, found.now) if is_open_intention(row) else None,
            ended_at=sent.ended_at, ending=ending(row),
            lines=tuple(ShownLine(edge.type, edge.target)
                        for edge in found.lines.get(row.graph_id, ())),
            words=said, text=text, names=claim_names(row, text, self._guard.safe_text),
            thread=found.threads.get(row.graph_id),
            owed_to=owed_to(row, people),
        )

    def _words(self, row: GraphRow, found: _Found) -> tuple[str | None, Words]:
        """A row's words by id: her sentence, or what was said, which stays in a direct room."""
        if row.kind in ("claim", "intention"):
            raw = raw_text(row)
        elif row.source not in _WORDED:
            return None, "none"
        elif row.graph_id in found.direct:
            return None, "direct_room"
        else:
            raw = _item_text(row, found.messages)
        text = self._guard.safe_text(raw) if raw else None
        return text, "sent" if text else "none"


def _native(row: GraphRow) -> object:
    field_name = _OF_MESSAGE.get(row.source)
    return (row.image or {}).get(field_name) if field_name else None


def _item_text(row: GraphRow, messages: Mapping[int, tuple[bool, bool]]) -> str | None:
    """A message or its picture as it stands now, none once removed."""
    native = _native(row)
    if not isinstance(native, int) or messages.get(native, (False, True))[1]:
        return None
    if row.source == "messages":
        return raw_text(row)
    value = (row.image or {}).get("description")
    return value if isinstance(value, str) else None


def _author(row: GraphRow, messages: Mapping[int, tuple[bool, bool]]) -> str | None:
    """Who said or did an item: a raw person id, `nora`, or None for what came from outside."""
    image, source = row.image or {}, row.source
    if row.kind != "item":
        return None
    if source == "fetched_pages":
        return NORA  # A page is read by Nora.
    native = _native(row)
    if isinstance(native, int) and messages.get(native, (False, False))[0]:
        return NORA
    if source in ("messages", "message_reaction", "message_delete"):
        value = image.get("person_id")
    elif source == "social_item":
        value = image.get("person")
    elif source in ("media_item", "message_edit"):
        # Written with its message's author as its one identity.
        listed = image.get("identities")
        value = listed[0] if isinstance(listed, list | tuple) and len(listed) == 1 else None
    else:
        return None
    return value if isinstance(value, str) and value else None


def _by(author: str | None, people: Mapping[str, ActivePerson]) -> str | None:
    if author is None or author == NORA:
        return author
    # An author who can no longer be named is still someone, never «from outside».
    return people[author].id if author in people else UNNAMED


def _identities(row: GraphRow, messages: Mapping[int, tuple[bool, bool]]) -> Iterable[str]:
    """Whom a row names: as threads name a claim or an intention; else identities and author."""
    if row.kind in ("claim", "intention"):
        yield from named_people(row)
        return
    listed = (row.image or {}).get("identities")
    if isinstance(listed, list | tuple):
        yield from (p for p in listed if isinstance(p, str))
    author = _author(row, messages)
    if author is not None and author != NORA:
        yield author


def _people(
    row: GraphRow, messages: Mapping[int, tuple[bool, bool]],
    people: Mapping[str, ActivePerson],
) -> tuple[ActivePerson, ...]:
    if row.kind in ("claim", "intention"):
        return row_people(row, people)
    found = (people[p] for p in _identities(row, messages) if p in people)
    return tuple({person.id: person for person in found}.values())


def _sendable(opened: GraphReadResult[GraphRow]) -> GraphReadResult[GraphRow]:
    """`opened` with the rows a member may be sent, less any whose content is withheld."""
    if opened.status == "unavailable" and not opened.rows_withheld:
        raise Unsettled
    sent = tuple(row for row in opened.values if sent_as(row) is not None)
    kept = tuple(row for row in sent if row.unavailable is None)
    # Only a row that would be sent marks the answer: one never sent says nothing of itself.
    if opened.rows_withheld and kept == sent:
        return GraphReadResult("ok", kept)
    return replace(opened, values=kept)
