"""Authority-bound graph reads and their work receipts."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable, Collection, Iterable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Generic, Literal, Protocol, TypeVar, get_args
from zoneinfo import ZoneInfo

from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.sent import SentKind
from nora.domain.values import ensure_utc
from nora.memory.domain.exchanges import MAX_EXCHANGE_MESSAGES
from nora.memory.domain.graph import EdgeType, Kind, PointerKind
from nora.memory.domain.member_scope import MemberScope

if TYPE_CHECKING:
    from nora.memory.domain.holdings import Window
    from nora.memory.domain.retrieval import ReadingRoom

ReadAuthority = Literal["audience", "subject", "member", "mechanical", "operator"]
#: Partial and unavailable name their `cause`. A bound that was reached is a `stop`, beside any.
ReadStatus = Literal["ok", "partial", "unavailable"]
ReadOperation = Literal["open", "revisions", "edges", "lexical", "vector", "range", "page"]
ReadBound = Literal["anchors", "candidates", "edges", "rows", "breadth"]
#: `shape` is what a row is, when and whose, without its words: a member's range asks for it.
ReadProjection = Literal["structure", "shape", "content"]
OutsideSeedWindow = Literal["none", "witness", "unproved"]

EXACT_VECTOR_SCOPE_ROWS = 9100
LEXICAL_SCOPE_ROWS = 13_000
#: Up to how many newer items of its room a situation says a number: as many as one whole talk
#: holds. The number tells how stale it may be, and past a talk one more changes nothing in that.
NEWER_ITEMS = MAX_EXCHANGE_MESSAGES
#: Over how many versions a row is followed, on to what it is now or back to what it was: far more
#: than one has that is changed for years.
REVISIONS_FOLLOWED = 256


@dataclass(frozen=True, slots=True)
class SeedWindow:
    since: datetime
    until: datetime

    def __post_init__(self) -> None:
        if (self.since.utcoffset() is None or self.until.utcoffset() is None
                or self.since > self.until):
            raise ValueError("invalid graph seed window")


@dataclass(frozen=True, slots=True)
class GraphReadTime:
    clock: datetime
    event_ceiling: datetime | None = None
    system_at: datetime | None = None
    seed_window: SeedWindow | None = None

    def __post_init__(self) -> None:
        times = (self.clock, self.event_ceiling, self.system_at)
        if any(at is not None and at.utcoffset() is None for at in times):
            raise ValueError("graph read time must be timezone-aware")
        if self.event_ceiling is not None and self.system_at is not None:
            raise ValueError("graph read takes one time domain")
        # In UTC, so that what is counted back from it is that long over a clock change too.
        for name, at in zip(("clock", "event_ceiling", "system_at"), times, strict=True):
            object.__setattr__(self, name, None if at is None else ensure_utc(at))

    @property
    def seed_end(self) -> datetime | None:
        if self.seed_window is None:
            return self.event_ceiling
        if self.event_ceiling is None:
            return self.seed_window.until
        return min(self.seed_window.until, self.event_ceiling)

    def admits_seed(self, at: datetime | None) -> bool:
        window = self.seed_window
        end = self.seed_end
        return window is None or (
            at is not None and end is not None and window.since <= at <= end
        )


@dataclass(frozen=True, slots=True)
class GraphReadBudget:
    anchors: int
    candidates: int
    edges: int
    rows: int
    seconds: float

    def __post_init__(self) -> None:
        if min(self.anchors, self.candidates, self.edges, self.rows) < 1:
            raise ValueError("graph read bounds must be positive")
        if not 0 < self.seconds < float("inf"):
            raise ValueError("graph read time budget must be finite and positive")


@dataclass(frozen=True, slots=True)
class GraphStop:
    operation: ReadOperation
    bound: ReadBound

    @property
    def cause(self) -> str:
        return f"{self.operation}_{'limit' if self.operation == self.bound else self.bound}"


#: Why a read can end where there is more than fits: what it gives is right as far as it goes. Any
#: other reason is something that should have been looked at and was not, or was not to the end.
LIMITS = frozenset({
    "rows", "depth", "fan_out", "time_window",
    # A block's own places, and what a pass is told to start from.
    "claims_rows", "profile_evidence_limit", "standing_limit",
    "anchor_secondary_bound", "anchor_links_bound", "review_target_bound",
    *(GraphStop(operation, bound).cause for operation in get_args(ReadOperation)
      for bound in get_args(ReadBound)),
})


def told_apart(reasons: Iterable[str | None]) -> tuple[tuple[str, ...], str | None]:
    """Of the reasons why a read ended: its limits, and all that was not read."""
    given = dict.fromkeys(one for told in reasons if told for one in told.split(", "))
    return (tuple(one for one in given if one in LIMITS),
            ", ".join(one for one in given if one not in LIMITS) or None)


def ending_note(limits: Iterable[str], cause: str | None) -> str:
    """How a read ended, in the same words wherever the model reads one."""
    more, unread = ", ".join(limits), cause and f"Not all of this could be read ({cause})."
    return " ".join(filter(None, (more and f"There is more than is shown ({more}).", unread)))


_Row = TypeVar("_Row")
_Other = TypeVar("_Other")


#: A row was left out because past the versions a read follows nobody knows which one stands.
REVISIONS_UNREAD = "revisions_unread"
#: A row was left out because nobody could look which acquaintance is whom.
LINKS_UNREAD = "acquaintance_links_unread"

#: Causes that omit only their own row or its payload: the read's other rows still hold.
ROW_UNAVAILABLE = ("aggregate_after_clock", "aggregate_input_revoked", LINKS_UNREAD)


@dataclass(frozen=True, slots=True)
class GraphReadResult(Generic[_Row]):
    status: ReadStatus
    values: tuple[_Row, ...] = ()
    #: A bound that was reached: there is more than fits.
    stop: GraphStop | None = None
    #: What was not read. It says nothing of `stop`, nor `stop` of it: both are told.
    cause: str | None = None
    outside_seed_window: OutsideSeedWindow = "none"

    def __post_init__(self) -> None:
        if (self.status == "ok") != (self.cause is None):
            raise ValueError("a graph read that is not ok names its cause, and only that one")

    @property
    def reasons(self) -> tuple[str, ...]:
        """Why these are not all, as `told_apart` takes them."""
        return tuple(filter(None, (self.stop.cause if self.stop else None, self.cause)))

    @property
    def whole(self) -> bool:
        """These are all: nothing was left unread and no bound was reached."""
        return not self.reasons

    def carrying(self, values: tuple[_Other, ...]) -> GraphReadResult[_Other]:
        """What was made of these rows, which ended as they did."""
        return GraphReadResult(self.status, values, self.stop, self.cause)

    @property
    def rows_withheld(self) -> bool:
        """Unavailable for single rows only: its other values are the rest of the answer."""
        return self.status == "unavailable" and self.cause in ROW_UNAVAILABLE


@dataclass(frozen=True, slots=True)
class GraphRow:
    unit: str
    graph_id: str
    kind: Kind
    source: str
    state: str
    event_time: datetime | None
    replaces: str | None = None
    deleted_source: bool = False
    edge: GraphEdge | None = None
    image: Mapping[str, object] | None = None
    pointer: tuple[PointerKind, str] | None = None
    asserted_at: datetime | None = None
    origin_room: str | None = None
    exposure: str | None = None
    possible_successor: bool | None = None
    content_hash: str | None = None
    # Removed by a revocation: its content, origin room and time are withheld.
    revoked: bool = False
    valid_to: datetime | None = None
    #: A claim's part, so a read can keep learned skills to the passes that list them.
    part: str | None = None
    #: When an intention ended; a structure read carries it, so an order never needs content.
    ended_at: datetime | None = None
    #: Which of `ROW_UNAVAILABLE` withholds this row's content; a structure read says it too.
    unavailable: str | None = None


@dataclass(frozen=True, slots=True)
class GraphEdge:
    source: str
    target: str
    type: EdgeType


@dataclass(frozen=True, slots=True)
class GraphStep:
    """One step of a walk: from the row `start` along `edge` to `row`."""

    start: str
    edge: GraphEdge
    row: GraphRow


@dataclass(frozen=True, slots=True)
class MessageGraphKey:
    native_id: int
    graph_id: str


@dataclass(frozen=True, slots=True)
class EntityGraphKey:
    kind: PointerKind
    ref: str
    graph_id: str


@dataclass(frozen=True, slots=True)
class ReadyGraphInput:
    event_time: datetime
    graph_id: str
    source: str
    stimulus: GraphStimulus | None = None


@dataclass(frozen=True, slots=True)
class UnknownReplayInputs:
    """Registered inputs readiness could not prove, grouped by what bounds them."""

    source: str
    origin_room: str | None
    located: bool  # False: the row could not be read, so no slice bound excludes it.
    in_window: bool
    count: int


@dataclass(frozen=True, slots=True)
class ReplayReadyPage:
    items: tuple[ReadyGraphInput, ...]
    after: tuple[datetime, str] | None
    stale_membership: tuple[str, ...]


class GraphReadSession(Protocol):
    @property
    def unit(self) -> str: ...

    async def open_rows(
        self,
        graph_ids: tuple[str, ...],
        *,
        projection: ReadProjection = "content",
    ) -> GraphReadResult[GraphRow]: ...

    async def resolve_rows(
        self,
        graph_ids: tuple[str, ...],
        *,
        retain_inactive_anchor: bool = True,
    ) -> GraphReadResult[GraphRow]: ...

    async def edges(
        self,
        endpoints: tuple[str, ...],
        types: tuple[EdgeType, ...] = (),
    ) -> GraphReadResult[GraphRow]: ...

    async def lexical(self, query: str) -> GraphReadResult[GraphRow]: ...

    async def vector(self, embedding: list[float], model: str) -> GraphReadResult[GraphRow]: ...

    async def message_keys(self, ids: tuple[int, ...]) -> GraphReadResult[MessageGraphKey]: ...

    async def entity_keys(
        self,
        pointers: tuple[tuple[PointerKind, str], ...],
    ) -> GraphReadResult[EntityGraphKey]: ...

    async def later_items(self, claim: str, until: datetime) -> GraphReadResult[GraphRow]: ...

    async def newer_items(
        self, room: str, since: tuple[datetime, ...], until: datetime,
    ) -> GraphReadResult[int | None]: ...


@dataclass(frozen=True, slots=True)
class MessageMedia:
    """A picture or a film one message carried: its row, still to be admitted by itself, the
    handle its message names it by, what kind of thing that says it is, and the message's row."""

    message: int
    graph_id: str
    handle: str
    kind: SentKind | None
    carrier: str = ""


@dataclass(frozen=True, slots=True)
class DeedAccount:
    """What a member may be told of a deed: never the deed row, which stays internal."""

    intention: str
    text: str | None
    outcome: str | None
    incomplete: bool
    at: datetime | None


@dataclass(frozen=True, slots=True)
class SkillAccount:
    """What a member read tells of a learned skill; its steps and its row never leave the read."""

    name: str
    when: str
    tools: tuple[str, ...]
    learned_at: datetime
    #: How many rows it cites, along its revisions.
    rests_on: int
    #: What spoke for and against it since, in what this member may be told of.
    support: int
    contradiction: int


@dataclass(frozen=True, slots=True)
class HeldWords:
    """What the index finds one row by: its text, what a claim is called, the room it was said in,
    and of a talk, where they were read, the messages its lines are of, None for one unsaid."""

    source: str
    text: str
    called: str = ""
    room: str | None = None
    said: tuple[str | None, ...] | None = None


#: The same words as the reader is shown them, None where there are none.
ShownWords = Callable[[HeldWords], HeldWords | None]


class MemberGraphRead(Protocol):
    """A member-authority read: each row is one the viewer's clearance permits, or absent."""

    scope: MemberScope
    snapshot: Any
    zone: ZoneInfo

    async def open_rows(
        self, graph_ids: tuple[str, ...], *, projection: ReadProjection = "content",
    ) -> GraphReadResult[GraphRow]: ...

    async def edge_batch(
        self, endpoints: tuple[str, ...], types: tuple[EdgeType, ...] = (),
    ) -> tuple[GraphReadResult[GraphRow], dict[str, GraphRow]]: ...

    async def anchor_candidates(
        self, room: str | None = None, *, with_event: bool = False,
    ) -> GraphReadResult[GraphRow]: ...

    def open_situations(
        self, *, room: str | None, people: tuple[str, ...], thing: str | None, quiet: bool,
        after: tuple[datetime, str] | None, step: int,
    ) -> AsyncGenerator[GraphReadResult[GraphRow], None]: ...

    async def cut_words(
        self, texts: tuple[str, ...], *, singles: bool,
    ) -> GraphReadResult[frozenset[str]]: ...

    async def stopped(self, intentions: tuple[str, ...]) -> GraphReadResult[str]: ...

    async def deed_accounts(
        self, intentions: tuple[str, ...], *, projection: ReadProjection = "content",
    ) -> GraphReadResult[DeedAccount]: ...

    async def sighted(
        self, posts: tuple[str, ...],
    ) -> GraphReadResult[tuple[str, tuple[str, ...]]]: ...

    async def changed_by(
        self, intentions: tuple[str, ...],
    ) -> GraphReadResult[tuple[str, str]]: ...

    async def current(
        self, graph_ids: tuple[str, ...],
    ) -> GraphReadResult[tuple[str, GraphRow]]: ...

    async def items_since(
        self, room: str, since: tuple[datetime, ...],
    ) -> GraphReadResult[int | None]: ...

    async def holdings(
        self, span: Window, after: tuple[datetime, str] | None, limit: int,
    ) -> GraphReadResult[GraphRow]: ...

    async def open_holdings(self, after: str | None, limit: int) -> GraphReadResult[GraphRow]: ...

    async def holding_lines(self, sources: tuple[str, ...]) -> GraphReadResult[GraphEdge]: ...

    async def holding_messages(
        self, native_ids: tuple[int, ...],
    ) -> GraphReadResult[tuple[int, bool, bool, str | None]]: ...

    async def message_media(
        self, native_ids: tuple[int, ...],
    ) -> GraphReadResult[MessageMedia]: ...

    async def newest_media(
        self, graph_ids: tuple[str, ...], each: int,
    ) -> GraphReadResult[tuple[str, int, MessageMedia]]: ...

    async def told_as(
        self, graph_ids: tuple[str, ...],
    ) -> GraphReadResult[tuple[str, str]]: ...

    async def holding_notes(
        self, targets: tuple[str, ...],
    ) -> GraphReadResult[tuple[str, str]]: ...

    async def standing(self, versions: tuple[str, ...]) -> GraphReadResult[str]: ...

    async def learned_skills(self) -> GraphReadResult[SkillAccount]: ...

    @property
    def left_out(self) -> str | None: ...

    async def current_found(self, graph_ids: tuple[str, ...]) -> GraphReadResult[GraphRow]: ...

    async def by_words(
        self, words: str, places: int, shown: ShownWords,
    ) -> GraphReadResult[GraphRow]: ...

    async def around(
        self, rows: tuple[str, ...], seen: Collection[str], places: int,
    ) -> GraphReadResult[GraphStep]: ...

    async def opted_out(self) -> frozenset[str]: ...

    def from_direct_room(self, row: GraphRow) -> bool: ...


class GraphQueryEngine(Protocol):
    def open_audience(
        self,
        room: ReadingRoom,
        concerns: frozenset[str],
        time: GraphReadTime,
        budget: GraphReadBudget,
    ) -> AbstractAsyncContextManager[GraphReadSession]: ...

    def open_mechanical(
        self, unit: str, time: GraphReadTime, budget: GraphReadBudget,
    ) -> AbstractAsyncContextManager[GraphReadSession]: ...

    def open_operator(
        self, unit: str, time: GraphReadTime, budget: GraphReadBudget,
    ) -> AbstractAsyncContextManager[GraphReadSession]: ...

    def open_member(
        self, unit: str, viewer: str, time: GraphReadTime, budget: GraphReadBudget, *,
        outside: bool = False,
    ) -> AbstractAsyncContextManager[MemberGraphRead]: ...
