"""Holdings: what Nora holds, her claims and intentions, as one member may see them over time.

Pure rules (docs/design/api/contracts.md «Reading»): the window a range reads, the cursor that
walks it, and the state a row is sent as. Which rows a member may see is the member
authority's alone.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta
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
#: Lines one row may carry and one page may carry, both counted once admitted; and the edges
#: examined leaving one row, far above any real row, so the work stays bounded.
LINES_PER_ROW = 64
LINES_PER_PAGE = 8000
LINES_EXAMINED_PER_ROW = 1024

HoldingState = Literal["current", "disputed", "settled", "open", "ended"]
_SENT_PARTS = frozenset({"fact", "trait", "guess", "situation"})


@dataclass(frozen=True, slots=True)
class Window:
    """A range's time span: after `since`, up to and including `until`."""

    since: datetime
    until: datetime


@dataclass(frozen=True, slots=True)
class Sent:
    """The state a row is sent as, and when it ended where it did."""

    state: HoldingState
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
    if row.kind == "intention":
        if row.state == "open":
            return Sent("open")
        return Sent("ended", row.ended_at) if row.state == "ended" else None
    if row.kind != "claim" or row.part not in _SENT_PARTS:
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


def is_open_holding(row: GraphRow) -> bool:
    """An open intention or a situation not yet closed: what `open=true` returns."""
    found = sent_as(row)
    if found is None:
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
