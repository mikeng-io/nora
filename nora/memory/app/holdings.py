"""Read use case for `graph` `holdings`, for one member: what happened, what was counted, her claims
and intentions. A list gives shapes; words are read by id or found by a query, and a direct room's
stay in it. Every row and line is what the member authority admits (contracts.md «Reading»), asked
again before release. A row that only holds another is told as that one, and one that says nothing
is not told."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from copy import copy
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import partial
from typing import Literal

from nora.domain.api import InvalidCursorError, NamedRoom, Page, Read, ReadOutcome
from nora.domain.identity import room_handle
from nora.domain.lineage import Lineage
from nora.domain.managed import CheckResult
from nora.domain.managed_ports import BindingStore
from nora.domain.models import emoji_display
from nora.domain.sent import SentThing
from nora.memory.app.api_reads import (
    DEFAULT_READ_TIMEOUT_SECONDS,
    ActivePerson,
    NotVisible,
    ReleaseGuard,
    RoomLabel,
    T,
    TextScreen,
    Unsettled,
    in_turns,
    now_utc,
)
from nora.memory.app.holding_query import Reached, Unread, Way, find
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
from nora.memory.app.row_words import SOURCES_OF_WORDS, about_of, lead_ids, own_words, what_of
from nora.memory.app.sent_things import Sent as SentThings
from nora.memory.app.sent_things import carried_by, said_in, screened, sent_with
from nora.memory.app.shown_words import as_shown
from nora.memory.app.threads import thread_of
from nora.memory.domain.holdings import (
    FORMS,
    LINES_PER_ROW,
    MAX_FOUND,
    MAX_HOLDINGS_PAGE,
    HoldingCursor,
    HoldingState,
    Sent,
    gave_way,
    says_what_it_was,
    sent_as,
    window,
)
from nora.memory.domain.query_engine import (
    LINKS_UNREAD,
    GraphEdge,
    GraphReadBudget,
    GraphReadResult,
    GraphRow,
)
from nora.memory.domain.query_engine import (
    MemberGraphRead as MemberRead,
)
from nora.memory.domain.threads import due_at, is_open_intention
from nora.memory.domain.told_of import acquaintances_in

log = logging.getLogger("nora.memory.holdings")

_SOURCE = "graph.holdings"
_PAGE = MAX_HOLDINGS_PAGE + 1
#: One read's work: a page and the one row after it, within the usual time limit. Lines are
#: admitted in pieces below `edges`, so the time limit alone bounds how many a page examines.
HOLDING_BUDGET = GraphReadBudget(
    anchors=_PAGE, candidates=_PAGE, edges=2 * LINES_PER_ROW * _PAGE, rows=_PAGE, seconds=5.0,
)
_CONFIDENCE = frozenset({"low", "medium", "high"})
_FORMS = frozenset({"achieve", "maintain"})
#: `by` for what Nora said or did herself, and for a person who can no longer be named.
UNNAMED = "unnamed"
#: Rows whose message is asked whether it is Nora's and stands removed, by its native id.
_OF_MESSAGE = {"messages": "id", "media_item": "message_id", "message_edit": "message_id"}

_BASIS = {"item": "observed", "aggregate": "computed", "claim": "inferred",
          "intention": "committed"}

#: An entity is given by a query alone.
HoldingKind = Literal["item", "aggregate", "claim", "intention", "entity"]
#: What `text` holds: the words, words not sent in this answer, words that stay in a direct
#: room, or no words to give.
Words = Literal["sent", "not_sent", "direct_room", "none"]


@dataclass(frozen=True)
class ShownLine:
    type: str
    to: str


@dataclass(frozen=True)
class ShownBefore:
    """What a row said until it was revised, and when that had been written."""

    text: str
    names: ClaimNames
    due_at: datetime | None
    written_at: datetime | None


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
    #: A claim's parts, given wherever its words are; of a conversation the title of a note on it.
    names: ClaimNames = field(default_factory=ClaimNames)
    thread: str | None = None
    unit: str | None = None
    #: What the message it is, or is of, was sent with; and a message as Nora has it, for her.
    attached: tuple[SentThing, ...] = ()
    kept: str | None = None
    #: Whom an intention is owed to: a person's id or `nora`.
    owed_to: str | None = None
    #: The message a reaction, an edit, a pin or a count is of, where the viewer may see it.
    of: str | None = None
    #: Which change or object it is, or how a reaction or a count reads.
    what: str | None = None
    emoji: str | None = None
    replies: int | None = None
    reactions: int | None = None
    #: When Nora wrote a claim or an intention as it stands, and what it said before that.
    written_at: datetime | None = None
    before: ShownBefore | None = None
    basis: str | None = None
    #: Of a row a query found, the edges that led to it from where the query started.
    way: Way = ()


@dataclass(frozen=True)
class _Message:
    """What is known of a message a row names, before anybody is told of it."""

    nora: bool
    gone: bool
    graph_id: str | None


@dataclass(frozen=True)
class _Found:
    """What one snapshot admitted: the rows, their lines and rooms, and any bound reached."""

    rows: tuple[GraphRow, ...]
    lines: Mapping[str, tuple[GraphEdge, ...]]
    rooms: Mapping[str, NamedRoom]
    now: datetime
    complete: bool = True
    #: It is not complete only because a row has more lines than it is given with.
    cut: bool = False
    #: What of them was not read: all their lines in the time there was, or who may see them.
    unread: tuple[Unread, ...] = ()
    more: bool = False
    #: The walk spent its bound before its end, or an id asked for was not read.
    stopped: bool = False
    threads: Mapping[str, str | None] = field(default_factory=dict)
    #: The messages the rows name.
    messages: Mapping[int, _Message] = field(default_factory=dict)
    #: Of each row about messages, the first of them that says something; and of a conversation, its
    #: notes, newest first.
    about: Mapping[str, GraphRow] = field(default_factory=dict)
    notes: Mapping[str, tuple[GraphRow, ...]] = field(default_factory=dict)
    sent: SentThings = field(default_factory=dict)
    #: The version before of each row that is told with it, as far as the viewer may see it.
    before: Mapping[str, GraphRow] = field(default_factory=dict)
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

    def _for_one_read(self) -> HoldingReads:
        """These reads with one screen for all the texts of one: a query has very many."""
        one = copy(self)
        one._guard = self._guard.for_one_read()
        return one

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
            opened, _ = await _told(read, ids)
            if not opened.values and len(ids) == 1:
                raise Unsettled if opened.rows_withheld else NotVisible
            return await self._found(read, opened, len(ids), words=True)

        read_so: list[_Found] = []

        async def _answer() -> Page[ShownHolding]:
            found, shown = await self._read(viewer, unit, _work, words=True)
            read_so.append(found)
            return Page(items=shown, order="ids",
                        complete=found.complete and not found.stopped)

        return _naming_lines(await self._guard.answer(_answer), read_so)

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
            opened, told = await _told(
                read, tuple(dict.fromkeys(row.graph_id for _, row in reached.values)))
            heads.update((key, told[row.graph_id]) for key, row in reached.values
                         if row.graph_id in told)
            if opened.whole:
                opened = reached.carrying(opened.values)
            return await self._found(read, opened, len(ids), words=True)

        async def _answer() -> Mapping[str, ShownHolding]:
            found, rows = await self._read(viewer, unit, _work, words=True)
            read_so.append(found)
            shown = {row.id: row for row in rows}
            return {key: shown[head] for key, head in heads.items() if head in shown}

        return await self._guard.answer(
            _answer, complete=lambda: not any(found.stopped for found in read_so))

    async def list_found(
        self, viewer: str, *, unit: str, words: str | None = None, ids: tuple[str, ...] = (),
        limit: int = MAX_FOUND,
    ) -> Read[Page[ShownHolding]]:
        """What `words` find and what the links of that and of the rows `ids` lead to, with words
        and with the way to each; a row named and not seen is one that is not there."""
        found_so: list[Reached] = []

        async def _work(reads: HoldingReads, read: MemberRead) -> _Found:
            reached = await find(read, words=words, ids=ids, places=min(limit, MAX_FOUND),
                                 shown=partial(as_shown, reads._guard.safe_text,
                                               read.scope.clearance.here))
            found_so.append(reached)
            if not reached.ways and not reached.limits:
                raise Unsettled if reached.unread else NotVisible
            opened = await read.open_rows(reached.in_order())
            if opened.status == "unavailable" and not opened.rows_withheld:
                raise Unsettled
            return await reads._found(read, _whole_ways(opened, reached), limit, words=True)

        async def _answer() -> Page[ShownHolding]:
            reads = self._for_one_read()
            found, shown = await reads._read(viewer, unit, partial(_work, reads), words=True)
            [reached] = found_so
            if found.cut:
                reached.limits["lines"] = None
            reached.unread.update(dict.fromkeys(found.unread))
            return Page(
                items=tuple(replace(row, way=reached.ways[row.id]) for row in shown),
                order="derived,nearest", complete=not (reached.limits or reached.unread),
                limits=tuple(reached.limits))

        read = await self._guard.answer(
            _answer, complete=lambda: not any(reached.unread for reached in found_so))
        if read.outcome is not ReadOutcome.OK:
            return read
        return replace(read, failed_sources=tuple(
            f"{_SOURCE}.{what}" for reached in found_so for what in reached.unread))

    async def get_holding(self, viewer: str, *, holding_id: str) -> Read[ShownHolding]:
        """One row with words and thread, in whichever unit has it for the viewer; one told as
        another answers with that. Unavailable when a unit was not read and no other holds it."""
        shown: list[_Found] = []

        async def _work(read: MemberRead) -> _Found:
            opened, _ = await _told(read, (holding_id,))
            if not opened.whole:
                raise Unsettled
            if not (rows := opened.values):
                raise NotVisible
            found = await self._found(read, opened, 1, words=True)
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

        return _naming_lines(await self._guard.answer(
            _answer, complete=lambda: all(f.complete for f in shown)), shown)

    async def _list(
        self, viewer: str, unit: str, work: Callable[[MemberRead], Awaitable[_Found]], order: str,
        place: Callable[[GraphRow], HoldingCursor],
    ) -> Read[Page[ShownHolding]]:
        read_so: list[_Found] = []

        async def _answer() -> Page[ShownHolding]:
            found, shown = await self._read(viewer, unit, work)
            read_so.append(found)
            last = found.rows[-1] if found.rows else None
            follows = last is not None and (
                found.more or found.stopped or not found.complete)
            # A walk that stopped is not a gap where the cursor goes on from its last row.
            return Page(items=shown, order=order,
                        complete=found.complete and not (found.stopped and last is None),
                        next_cursor=place(last).token() if follows and last else None)

        return _naming_lines(await self._guard.answer(_answer), read_so)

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
        self, read: MemberRead, result: GraphReadResult[GraphRow], limit: int, *,
        words: bool = False,
    ) -> _Found:
        """The page's rows, their lines and rooms, and with `words` what they are about."""
        if result.status == "unavailable" and not result.rows_withheld:
            raise Unsettled
        rows = result.values[:limit]
        lines = await read.holding_lines(tuple(row.graph_id for row in rows))
        if lines.status == "unavailable" and not lines.rows_withheld:
            raise Unsettled
        by_row: dict[str, list[GraphEdge]] = {}
        for edge in lines.values:
            by_row.setdefault(edge.source, []).append(edge)
        messages = await _messages(read, (
            key for row in rows for key in (_native(row), about_of(row) if words else None)))
        about, notes = ({}, {}) if not words else (
            await _about(read, rows, messages), await _notes(read, rows))
        sent = await sent_with(read, (*rows, *about.values())) if words else {}
        before = await _before(read, rows) if words else {}
        return _Found(
            rows=rows, lines={key: tuple(edges) for key, edges in by_row.items()},
            rooms=self._rooms(read, rows), now=self._guard.read_clock(),
            complete=lines.whole and not result.rows_withheld,
            cut=lines.stop is not None and not (lines.rows_withheld or result.rows_withheld),
            unread=(*(("lines",) if lines.status == "partial" else ()),
                    *(("access",) if lines.rows_withheld or result.rows_withheld else ())),
            more=len(result.values) > limit, stopped=not result.whole,
            messages=messages, about=about, notes=notes, sent=sent, before=before,
            direct=frozenset(row.graph_id for row in rows if read.from_direct_room(row)),
        )

    def _rooms(self, read: MemberRead, rows: Iterable[GraphRow]) -> dict[str, NamedRoom]:
        # Only a shared room the viewer may view now is named, under the rooms list's id.
        rooms: dict[str, NamedRoom] = {}
        for ref in {row.origin_room for row in rows if row.origin_room}:
            key = read.scope.known.get(ref)
            if key is None or key not in read.scope.viewed:
                continue
            named = self._guard.room(ref, read.snapshot.rooms, self._room_label)
            rooms[ref] = NamedRoom(room_handle(key), named.name if named else None)
        return rooms

    def _render(
        self, row: GraphRow, found: _Found, people: Mapping[str, ActivePerson], *, words: bool,
    ) -> ShownHolding | None:
        entity = row.kind == "entity"
        sent = Sent(None) if entity else sent_as(row)
        if sent is None:
            return None
        image = row.image or {}
        claim = row.kind == "claim"
        form = FORMS.get(row.source) if row.kind in ("item", "aggregate") else (
            row.part if claim else _thing(row) if entity else image.get("form"))
        confidence = image.get("confidence") if claim or entity else None
        text, said = self._words(row, found) if words else (None, "not_sent")
        about = found.about.get(row.graph_id)
        attached = self._attached(about or row, found) if row.graph_id not in found.direct else ()
        counted = image if words and row.source == "rollup_response" else {}
        emoji = image.get("emoji") if row.source == "message_reaction" else None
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
            words=said, text=text, names=self._names(row, text, found),
            thread=found.threads.get(row.graph_id),
            owed_to=owed_to(row, people), what=what_of(row),
            of=about.graph_id if about and row.source != "graph_exchange" else None,
            emoji=self._guard.safe_text(emoji_display(emoji)) if words and isinstance(
                emoji, str) and row.graph_id not in found.direct else None,
            replies=_number(counted.get("replies")),
            reactions=_number(counted.get("reactions")),
            attached=attached, kept=self._kept(row, attached) if words else None,
            written_at=row.asserted_at if row.kind in ("claim", "intention") else None,
            before=self._before(row, found) if text is not None else None,
            basis=_BASIS.get(row.kind) or _text_of(image, "basis"),
        )

    def _before(self, row: GraphRow, found: _Found) -> ShownBefore | None:
        was = found.before.get(row.graph_id)
        raw = raw_text(was) if was is not None else None
        text = self._guard.safe_text(raw) if raw else None
        if was is None or text is None:
            return None
        # When it was due is told as it stood when it was changed.
        due = due_at(was, row.asserted_at or found.now) if was.kind == "intention" else None
        return ShownBefore(text, claim_names(was, text, self._guard.safe_text), due,
                           was.asserted_at)

    def _attached(self, row: GraphRow, found: _Found) -> tuple[SentThing, ...]:
        message = found.messages.get(_native(row))  # type: ignore[arg-type]
        things = () if message is None or message.gone else found.sent.get(row.graph_id, ())
        return screened(things, self._guard.safe_text)

    def _kept(self, row: GraphRow, attached: tuple[SentThing, ...]) -> str | None:
        """A message as Nora reads it: with the handles of what it was sent with."""
        if row.source == "media_item":
            return attached[0].marker if attached else None
        raw = raw_text(row) if row.source == "messages" and attached else None
        return self._guard.safe_text(raw) if raw else None

    def _names(self, row: GraphRow, text: str | None, found: _Found) -> ClaimNames:
        """What a claim is called; and a conversation by the newest of its notes that is."""
        notes = found.notes.get(row.graph_id, ())
        titles = (claim_names(note, "", self._guard.safe_text).title for note in notes)
        return claim_names(row, text, self._guard.safe_text) if row.kind == "claim" else (
            ClaimNames(title=next(filter(None, titles), None)))

    def _words(self, row: GraphRow, found: _Found) -> tuple[str | None, Words]:
        """Her sentence, or what was said, by the row or the message it is about."""
        if row.kind in ("claim", "intention"):
            raw = raw_text(row)
        elif row.kind == "entity":
            raw = _text_of(row.image or {}, "name")
        elif row.source not in SOURCES_OF_WORDS:
            return None, "none"
        elif row.graph_id in found.direct:
            return None, "direct_room"
        elif (about := found.about.get(row.graph_id)) is not None:
            raw = _item_text(about, found.messages)
        else:
            raw = _item_text(row, found.messages) if row.source in _OF_MESSAGE else own_words(row)
        text = self._guard.safe_text(raw) if raw else None
        return text, "sent" if text else "none"


def _whole_ways(
    opened: GraphReadResult[GraphRow], reached: Reached,
) -> GraphReadResult[GraphRow]:
    """`opened` without each row whose way passes one that was not opened after all."""
    there = {row.graph_id for row in opened.values}
    return replace(opened, values=tuple(
        row for row in opened.values
        if all({edge.source, edge.target} <= there for edge in reached.ways[row.graph_id])))


def _text_of(image: Mapping[str, object], name: str) -> str | None:
    value = image.get(name)
    return value if isinstance(value, str) else None


def _thing(row: GraphRow) -> str:
    """Whether an entity is somebody who is no member, or anything else people deal with."""
    lineage = Lineage.from_json((row.image or {}).get("lineage"), origin=row.origin_room)
    return "person" if acquaintances_in(lineage) else "thing"


def _native(row: GraphRow) -> object:
    field_name = _OF_MESSAGE.get(row.source)
    return (row.image or {}).get(field_name) if field_name else None


def _number(value: object) -> int | None:
    return value if type(value) is int else None


async def _told(
    read: MemberRead, ids: tuple[str, ...],
) -> tuple[GraphReadResult[GraphRow], Mapping[str, str]]:
    """The rows `ids` are told as, once each, and which each id is told as."""
    opened = _sendable(await read.open_rows(ids))
    result = await read.told_as(tuple(row.graph_id for row in opened.values))
    if not result.whole:
        raise Unsettled
    told, rows = dict(result.values), {row.graph_id: row for row in opened.values}
    if others := tuple(dict.fromkeys(key for key in told.values() if key not in rows)):
        more = _sendable(await read.open_rows(others))
        if not more.whole:
            raise Unsettled
        rows |= {row.graph_id: row for row in more.values}
    told = {key: held for key, held in told.items() if held in rows}
    return replace(opened, values=tuple(
        rows[key] for key in dict.fromkeys(told.values()))), told


async def _messages(read: MemberRead, natives: Iterable[object]) -> dict[int, _Message]:
    asked = tuple(dict.fromkeys(key for key in natives if isinstance(key, int)))
    if not asked:
        return {}
    found = await read.holding_messages(asked)
    if not found.whole:
        raise Unsettled
    return {key: _Message(nora, gone, graph_id) for key, nora, gone, graph_id in found.values}


async def _about(
    read: MemberRead, rows: tuple[GraphRow, ...], messages: dict[int, _Message],
) -> dict[str, GraphRow]:
    """The first message that says something each row is about; `messages` gains those it opened."""
    asked: dict[str, tuple[str, ...]] = {}
    for row in rows:
        native = about_of(row)
        message = messages.get(native) if native is not None else None
        ids = lead_ids(row) or ((message.graph_id,) if message and message.graph_id else ())
        if ids:
            asked[row.graph_id] = ids
    if not asked:
        return {}
    opened, told = await _told(read, tuple(dict.fromkeys(key for ids in asked.values()
                                                         for key in ids)))
    if opened.stop:
        raise Unsettled
    messages |= await _messages(read, (_native(row) for row in opened.values))
    by_id = {row.graph_id: row for row in opened.values}
    about = {}
    for key, ids in asked.items():
        held = [by_id[told[one]] for one in ids if one in told]
        # Without words anywhere, what the first of them was sent with says it.
        found = next((row for row in held if _item_text(row, messages)), None) or next(
            (row for row in held if row.source == "media_item" or carried_by(row)), None)
        if found is not None:
            about[key] = found
    return about


async def _before(
    read: MemberRead, rows: tuple[GraphRow, ...],
) -> dict[str, GraphRow]:
    """The version each row replaced, where the viewer may see it and all it came from stands."""
    asked = {row.replaces: row.graph_id for row in rows if row.replaces and says_what_it_was(row)}
    if not asked:
        return {}
    opened = await read.open_rows(tuple(asked))
    if opened.status == "unavailable" and not opened.rows_withheld:
        raise Unsettled
    were = tuple(row for row in opened.values if gave_way(row))
    standing = await read.standing(tuple(row.graph_id for row in were))
    if standing.status != "ok":
        raise Unsettled
    return {asked[row.graph_id]: row for row in were if row.graph_id in standing.values}


async def _notes(
    read: MemberRead, rows: tuple[GraphRow, ...],
) -> dict[str, tuple[GraphRow, ...]]:
    """The live claims about each conversation of `rows`, newest first."""
    talks = tuple(row.graph_id for row in rows if row.source == "graph_exchange")
    if not talks:
        return {}
    pairs = await read.holding_notes(talks)
    if not pairs.whole:
        raise Unsettled
    opened = _sendable(await read.open_rows(tuple(dict.fromkeys(
        note for _, note in pairs.values))))
    by_id = {row.graph_id: row for row in opened.values}
    return {talk: tuple(by_id[note] for key, note in pairs.values if key == talk
                        and note in by_id and by_id[note].state == "live") for talk in talks}


def _item_text(row: GraphRow, messages: Mapping[int, _Message]) -> str | None:
    """A message or its picture as it stands now, none once removed."""
    native = _native(row)
    message = messages.get(native) if isinstance(native, int) else None
    if message is None or message.gone:
        return None
    if row.source == "messages":
        return said_in(row)
    value = (row.image or {}).get("description")
    return value if isinstance(value, str) else None


def _author(row: GraphRow, messages: Mapping[int, _Message]) -> str | None:
    """Who said or did an item: a raw person id, `nora`, or None for what came from outside."""
    image, source = row.image or {}, row.source
    if row.kind != "item":
        return None
    if source == "fetched_pages":
        return NORA  # A page is read by Nora.
    native = _native(row)
    message = messages.get(native) if isinstance(native, int) else None
    if message is not None and message.nora:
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


def _identities(row: GraphRow, messages: Mapping[int, _Message]) -> Iterable[str]:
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
    row: GraphRow, messages: Mapping[int, _Message],
    people: Mapping[str, ActivePerson],
) -> tuple[ActivePerson, ...]:
    if row.kind in ("claim", "intention"):
        return row_people(row, people)
    found = (people[p] for p in _identities(row, messages) if p in people)
    return tuple({person.id: person for person in found}.values())


def _naming_lines(read: Read[T], found_so: Iterable[_Found]) -> Read[T]:
    """`read`, which says so where the lines of the rows it gives were not all read."""
    if read.outcome is not ReadOutcome.OK or not any("lines" in one.unread for one in found_so):
        return read
    return replace(read, complete=False, failed_sources=(f"{_SOURCE}.lines",))


def _sendable(opened: GraphReadResult[GraphRow]) -> GraphReadResult[GraphRow]:
    """`opened` with the rows a member may be sent, less any whose content is withheld."""
    if opened.status == "unavailable" and not opened.rows_withheld:
        raise Unsettled
    sent = tuple(row for row in opened.values if sent_as(row) is not None)
    kept = tuple(row for row in sent if row.unavailable is None)
    # Only a row that would be sent marks the answer: one never sent says nothing of itself.
    # Of one that nobody could look at it is not known whether it would be.
    if opened.rows_withheld and opened.cause != LINKS_UNREAD and kept == sent:
        return replace(opened, status="ok", cause=None, values=kept)
    return replace(opened, values=kept)
