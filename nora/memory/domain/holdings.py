"""Holdings: what Nora holds, as one member may see it over time: what happened, what was
counted, her claims and her intentions.

Pure rules (docs/design/api/contracts.md «Reading»): the window a range reads, the cursor that
walks it, the word each row is sent as, and its state. Which rows a member may see is the
member authority's alone.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import Literal

from nora.domain.api import InvalidCursorError, InvalidQueryError, decode_cursor, encode_cursor
from nora.memory.domain.graph import EdgeType
from nora.memory.domain.query_engine import GraphRow
from nora.memory.domain.time_trigger import aware_instant

#: The page opens on 90 days and goes back a year at most (a leap year's whole span).
DEFAULT_WINDOW = timedelta(days=90)
MAX_WINDOW = timedelta(days=366)
#: The largest page of the shape, and the most ids one words read names.
MAX_HOLDINGS_PAGE = 1000
MAX_HOLDING_IDS = 50
#: The lines a row's shape carries: the edges leaving it, of these types.
LINE_TYPES: tuple[EdgeType, ...] = ("cites", "draws_on", "rests_on", "serves", "closed_by")
#: Lines one row may carry and one page may carry, both counted once admitted; and how many edges
#: leaving one row are examined at a time, which is no bound of what is found.
LINES_PER_ROW = 64
LINES_PER_PAGE = 8000
LINES_EXAMINED_PER_ROW = 1024
#: The edges a query follows, either way: the lines, and what a row is about.
WALKED: tuple[EdgeType, ...] = ("about", *LINE_TYPES)
#: The most rows one query answers with.
MAX_FOUND = 100

HoldingState = Literal["current", "disputed", "settled", "open", "ended"]
SENT_PARTS = frozenset({"fact", "trait", "guess", "situation"})

#: The one word an item or an aggregate is sent as, by its table; never the table's name.
ITEM_FORMS = MappingProxyType({
    "messages": "message", "media_item": "media", "message_reaction": "reaction",
    "message_edit": "edit", "message_delete": "removal", "fetched_pages": "page",
    "social_item": "post", "platform_observation": "change",
})
AGGREGATE_FORMS = MappingProxyType({
    "graph_exchange": "exchange", "rollup_response": "count", "platform_object_state": "object",
})
FORMS = MappingProxyType({**ITEM_FORMS, **AGGREGATE_FORMS})
_PLAY = "what was played has no form here; what is concluded from it has"
_PRESENCE = "where somebody was is the map's to show; what is concluded from it is sent"
_INTERNAL = "internal: no page holds it"
#: Every other item source and aggregate family, and why it is never sent.
NOT_SENT = MappingProxyType({
    "activity_event": _PLAY, "activity_session": _PLAY, "rollup_coplay": _PLAY,
    "presence_event": _PRESENCE, "presence_stays": _PRESENCE, "presence_trips": _PRESENCE,
    "presence_derived_places": _PRESENCE, "presence_occupancy": _PRESENCE,
    "presence_place_rhythm": _PRESENCE, "presence_corridors": _PRESENCE,
    "presence_places": _PRESENCE, "rollup_colocation": _PRESENCE, "rollup_outing": _PRESENCE,
    "nora_act": _INTERNAL, "nora_act_outcome": _INTERNAL, "nora_pass_output": _INTERNAL,
    "computer_events": _INTERNAL, "tool_call_log": _INTERNAL, "watch_result": _INTERNAL,
    "forget_request": _INTERNAL, "dispute": _INTERNAL, "rollup_tie": _INTERNAL,
    "rollup_daybook": _INTERNAL, "claim_support": _INTERNAL, "intention_verdict": _INTERNAL,
    "lesson_tally": _INTERNAL, "graph_deed": "a deed: only its account is read, on a thread",
    "intention_stop": "how an intention ended, which the intention itself is sent as",
    "social_item_count": "a reading of a post's counts, not something that happened",
    "social_item_state": "a reading of a post's state at its source, not something that happened",
    "social_poll": "Nora's check of an account's feed, not something that happened",
})


@dataclass(frozen=True, slots=True)
class Window:
    """A range's time span: after `since`, up to and including `until`."""

    since: datetime
    until: datetime


@dataclass(frozen=True, slots=True)
class Sent:
    """The state a row is sent as, none for an item or aggregate, and when it ended."""

    state: HoldingState | None
    ended_at: datetime | None = None


def window(since: datetime | None, until: datetime | None, now: datetime) -> Window:
    """The window a request asks for: `until` defaults to now and `since` to 90 days before it;
    one that ends before it starts or spans more than a year is a bad request."""
    end = until or now
    start = since or end - DEFAULT_WINDOW
    if end <= start or end - start > MAX_WINDOW:
        raise InvalidQueryError("invalid window")
    return Window(start, end)


def sent_as(row: GraphRow) -> Sent | None:
    """The state a row is sent as, or None for one the shape never sends."""
    if row.deleted_source or row.revoked:
        return None
    if row.kind in ("item", "aggregate"):
        # What happened, or what was counted, has no state of its own.
        return Sent(None) if row.source in FORMS else None
    if row.kind == "intention":
        if row.state == "open":
            return Sent("open")
        return Sent("ended", row.ended_at) if row.state == "ended" else None
    if row.kind != "claim" or row.part not in SENT_PARTS:
        return None
    if row.state == "live":
        return Sent("current")
    if row.state == "awaiting_weighing":
        return Sent("disputed")
    if row.state == "ended":
        # The engine reads a claim whose own valid time has passed as ended.
        return Sent("settled", row.valid_to)
    if row.state == "retired" and row.part == "situation":
        # A retirement is its own revision, asserted when the matter was closed.
        return Sent("settled", row.valid_to or row.asserted_at)
    return None


def is_found(row: GraphRow) -> bool:
    """Whether a query gives a row: what the shape sends, and a thing that rows are about. What only
    points at a person, a room, a unit or Nora is no thing: its rows name whom and where."""
    if row.deleted_source or row.unavailable is not None:
        return False
    if row.kind == "entity":
        return row.state == "admitted" and row.pointer is None and not row.revoked
    return sent_as(row) is not None


def _of_a_matter(row: GraphRow) -> bool:
    return row.kind == "intention" or (row.kind == "claim" and row.part == "situation")


def says_what_it_was(row: GraphRow) -> bool:
    """Whether a row is told with what it said before it was revised: what goes on and what Nora
    means to do; never a belief about somebody, whom an old mistake about them would follow."""
    return row.replaces is not None and _of_a_matter(row)


def gave_way(row: GraphRow) -> bool:
    """Whether a version was only replaced by the next one, and not hidden, disputed or let go."""
    return (row.state == "superseded" and _of_a_matter(row) and not row.deleted_source
            and not row.revoked and row.unavailable is None)


def is_open_holding(row: GraphRow) -> bool:
    """An open intention or a situation not yet closed: what `open=true` returns."""
    found = sent_as(row)
    if found is None or found.state is None:
        return False
    return found.state == "open" or (row.part == "situation" and found.state == "current")


def _tag(unit: str) -> str:
    return hashlib.sha256(unit.encode()).hexdigest()[:16]


@dataclass(frozen=True, slots=True)
class HoldingCursor:
    """Where a walk stopped: the last row it returned, in the query that returned it."""

    unit: str
    span: Window | None
    at: datetime | None
    id: str

    def token(self) -> str:
        if self.span is None or self.at is None:
            return encode_cursor({"q": _tag(self.unit), "o": True, "i": self.id})
        return encode_cursor({
            "q": _tag(self.unit), "s": self.span.since.isoformat(),
            "e": self.span.until.isoformat(), "t": self.at.isoformat(), "i": self.id,
        })

    @classmethod
    def parse(cls, token: str, unit: str, *, opened: bool) -> HoldingCursor:
        """The cursor `token` holds, for this unit and this kind of walk; any other is refused."""
        data = decode_cursor(token)
        row = data.get("i")
        if data.get("q") != _tag(unit) or not isinstance(row, str) or not row:
            raise InvalidCursorError("invalid cursor")
        if opened:
            if set(data) != {"q", "o", "i"} or data.get("o") is not True:
                raise InvalidCursorError("invalid cursor")
            return cls(unit, None, None, row)
        since, until, at = (aware_instant(data.get(key)) for key in ("s", "e", "t"))
        if set(data) != {"q", "s", "e", "t", "i"} or since is None or until is None or at is None:
            raise InvalidCursorError("invalid cursor")
        if until <= since or until - since > MAX_WINDOW:
            # A cursor carries no window a request could not ask for.
            raise InvalidCursorError("invalid cursor")
        return cls(unit, Window(since, until), at, row)
