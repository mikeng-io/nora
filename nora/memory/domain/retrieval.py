"""Inputs and explainable subgraph returned by a retrieval pass."""

from __future__ import annotations

from collections.abc import Awaitable, Iterable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import Literal, Protocol

from nora.domain.clearance import Clearance
from nora.domain.lineage import Lineage, LiveRoom, RenderRoom
from nora.domain.memory_index import QueryEmbedder
from nora.memory.domain.events import EventPlace, PartOfDay
from nora.memory.domain.exchanges import MAX_EXCHANGE_TEXT_BYTES
from nora.memory.domain.graph import ClaimPart, Kind, PointerKind
from nora.memory.domain.query_engine import told_apart
from nora.memory.domain.registration import AGGREGATE_FAMILIES, ITEM_SOURCES, SEARCHABLE_SOURCES

OccurrenceDelivery = tuple[datetime, Literal["sent", "not sent"]]
RetrievalStatus = Literal["ok", "partial", "nothing_found", "unavailable"]
RETRIEVAL_TIMEOUT_SECONDS = 12.0


SearchKind = Literal[
    "claim", "intention", "entity", "item", "message", "aggregate", "exchange", "place", "stay",
    "trip", "daybook", "colocation", "outing", "tie",
]
SEARCH_KINDS: Mapping[SearchKind, tuple[str, ...]] = {
    "claim": ("claim",),
    "intention": ("intention",),
    "entity": ("entity",),
    "item": tuple(ITEM_SOURCES),
    "message": ("messages",),
    "aggregate": tuple(AGGREGATE_FAMILIES),
    "exchange": ("graph_exchange",),
    "place": ("presence_derived_places",),
    "stay": ("presence_stays",),
    "trip": ("presence_trips",),
    "daybook": ("rollup_daybook",),
    "colocation": ("rollup_colocation",),
    "outing": ("rollup_outing",),
    "tie": ("rollup_tie",),
}
DEFAULT_EXACT_SEARCH_SOURCES = frozenset(SEARCHABLE_SOURCES)


@dataclass(frozen=True, slots=True)
class ReadingRoom:
    platform: str
    conversation_id: str
    live: LiveRoom | None = None
    expected_unit: str | None = None
    whole_unit: bool = False


@dataclass(frozen=True, slots=True)
class RetrievalScope:
    unit: str
    room: str
    is_dm: bool
    audience: frozenset[str]
    social_off: frozenset[str]
    as_of: datetime | None
    room_keys: Mapping[str, str]
    #: What the readers may be shown; None for a reader that no clearance is about.
    clearance: Clearance | None = None
    whole_unit: bool = False
    document_rooms: frozenset[str] = frozenset()
    unsettled: frozenset[str] = frozenset()  # existing channels the unit has no room for now

    @property
    def search_rooms(self) -> frozenset[str] | None:
        """References of every room a search may look in; None looks in all."""
        return None if self.clearance is None else self.clearance.rooms | self.clearance.told


@dataclass(frozen=True, slots=True)
class QuerySearch:
    """How this installation finds rows by words: what makes the vector of a question and which
    model its index holds, both None where it has no index by meaning, and whether titles count."""

    embedder: QueryEmbedder | None = None
    model: str | None = None
    titles: bool = False


@dataclass(frozen=True, slots=True)
class Meaning:
    """The vector of a question, None where nothing is found by meaning; or that it was not had."""

    vector: list[float] | None = None
    asked: bool = True


@dataclass(frozen=True, slots=True)
class ReaderAuthority:
    """What the reader of one search may see, determined inside that search's request snapshot.
    It is passed as an argument and never kept past the search."""

    reading: ReadingRoom
    target: RenderRoom
    scope: RetrievalScope
    dm_rooms: frozenset[str]
    #: Which snapshot it was determined in: only ever compared by identity.
    snapshot: object = field(repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class RetrievalBounds:
    depth: int
    fan_out: int
    rows: int
    since: datetime
    until: datetime
    ceiling: datetime | None = None
    #: How much of a pass's tool call is shown.
    call_bytes: int = MAX_EXCHANGE_TEXT_BYTES

    def __post_init__(self) -> None:
        if self.depth < 0 or self.fan_out < 1 or self.rows < 1:
            raise ValueError("invalid graph bounds")
        if self.since.tzinfo is None or self.until.tzinfo is None or self.since > self.until:
            raise ValueError("invalid graph time window")
        if self.ceiling is not None and self.ceiling.tzinfo is None:
            raise ValueError("invalid graph ceiling")


#: The places of what only a query's meaning found, beside the bound of rows: neither what its
#: words found nor what is new about that loses a place to them, or takes one.
NEAR_ROWS = 5

ClaimShare = Literal["profiles", "situations", "lessons", "skills"]
#: Each block's claims and their part of the row bound: no block's claims take another's places.
#: Together they stay within the two bounds of rows one load opens.
CLAIM_SHARES: Mapping[ClaimShare, tuple[tuple[ClaimPart, ...], float]] = {
    "profiles": (("fact", "trait", "guess"), 1),
    "situations": (("situation",), 0.5),
    "lessons": (("lesson",), 0.25),
    "skills": (("skill",), 0.25),
}


@dataclass(frozen=True, slots=True)
class RetrievalAnchors:
    graph_ids: tuple[str, ...] = ()
    handles: tuple[str, ...] = ()
    query: str = ""
    exact_terms: tuple[str, ...] = ()
    kind: SearchKind | None = None
    person_ids: tuple[str, ...] = ()
    sender_ids: tuple[str, ...] = ()
    include_settled: bool = False
    #: Whoever searches named the time, which is a question of its own.
    by_time: bool = False
    #: Only the messages of the room that is read, not of every room its readers are in.
    this_room: bool = False

    @property
    def asks(self) -> bool:
        """Whether this selects rows of its time by themselves, with words or without."""
        return bool(self.query or self.exact_terms or self.kind or self.sender_ids or self.by_time)

    @property
    def only_time(self) -> bool:
        """Whether it names a time and perhaps a person, but neither words nor a kind."""
        return self.by_time and not (
            self.query or self.exact_terms or self.kind or self.sender_ids)


@dataclass(frozen=True, slots=True)
class EvidenceHandle:
    graph_id: str
    deleted_source: bool = False

    @property
    def handle(self) -> str:
        return f"graph:{self.graph_id}"


@dataclass(frozen=True, slots=True)
class RetrievedIdentity:
    id: str | None
    role: str


@dataclass(frozen=True, slots=True)
class RetrievedEdge:
    type: str
    source: str
    target: str


@dataclass(frozen=True, slots=True)
class RetrievedSupport:
    count: int
    last_evidenced_at: datetime


@dataclass(frozen=True, slots=True)
class RetrievedLessonTally:
    support: int
    contradiction: int


@dataclass(frozen=True, slots=True)
class RetrievedReference:
    label: str
    graph_id: str | None = None
    content: object = None
    withheld: bool = False
    exposure: str = "internal"
    source_rooms: frozenset[str] = frozenset()
    #: As `RetrievedRow.made_from`.
    made_from: Lineage | None = None


@dataclass(frozen=True, slots=True)
class RetrievedRow:
    graph_id: str
    kind: Kind
    source: str | None
    basis: str
    reasoning: str | None
    confidence: str | None
    occurred_at: datetime | None
    asserted_at: datetime
    valid_from: datetime | None
    valid_to: datetime | None
    state: str
    origin_room: str | None
    exposure: str
    identities: tuple[RetrievedIdentity, ...]
    content: object
    edges: tuple[RetrievedEdge, ...]
    evidence: tuple[EvidenceHandle, ...]
    close_when: Mapping[str, object]
    distance: int
    already_shown: bool
    unavailable: str | None = None
    part: ClaimPart | None = None
    part_of_day: PartOfDay | None = None
    places: tuple[EventPlace, ...] = ()
    due: date | None = None
    #: Who has to do it and for whom, by their ids.
    owed: tuple[str | None, str | None] = (None, None)
    repeats: object = None
    pointer_kind: PointerKind | None = None
    support: RetrievedSupport | None = None
    #: Up to `NEWER_ITEMS`; one more stands for all beyond.
    items_since: int | None = None
    items_since_cause: str | None = None
    lesson_tally: RetrievedLessonTally | None = None
    input_digest: str | None = None
    grade: str | None = None
    prediction: str | None = None
    references: tuple[RetrievedReference, ...] = ()
    #: Who said each line of a talk in a context; None where that message is not there.
    speakers: tuple[str | None, ...] = ()
    #: How a message, or each line of a talk, was said in a live call; None for any other.
    call_marks: tuple[str | None, ...] = ()
    #: Why the read that loaded this row left out an edge or a linked row.
    edge_cause: str | None = None
    pointer_ref: str | None = None
    room_id: str | None = None
    occurrence_delivery: OccurrenceDelivery | None = None
    source_rooms: frozenset[str] = frozenset()
    #: Of a settled plan, for a reflection alone: what was sent and what followed, each sentence
    #: with the message it tells.
    came_of: tuple[tuple[str | None, str], ...] = ()
    #: The sources of what is made from it, as `note_sources` takes them.
    made_from: Lineage | None = None

    def shown_ids(self) -> tuple[str, ...]:
        own = (self.graph_id,) if self.unavailable is None else ()
        references = (ref.graph_id for ref in self.references if not ref.withheld and ref.graph_id)
        return (*own, *references, *(key for key, _ in self.came_of if key))


def edge_causes(rows: Iterable[RetrievedRow]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(row.edge_cause for row in rows if row.edge_cause))


@dataclass(frozen=True, slots=True)
class RetrievalResult:
    status: RetrievalStatus
    bounds: RetrievalBounds
    rows: tuple[RetrievedRow, ...] = ()
    limits: tuple[str, ...] = ()
    cause: str | None = None
    new_count: int = 0
    match_count: int | None = None
    match_count_at_least: int | None = None
    coverage: Literal["complete", "partial"] | None = None
    raw_fallback: bool = False
    claims: RetrievalResult | None = None
    #: The claim shares that held more than their places.
    cut: frozenset[ClaimShare] = frozenset()
    #: The rows found by meaning alone.
    near: frozenset[str] = frozenset()
    #: Things that what came in may be about, each with its newest notes, of which the content is
    #: what they are called; None where they were not read.
    entities: tuple[tuple[RetrievedRow, tuple[RetrievedRow, ...]], ...] | None = None

    def of_share(self, share: ClaimShare) -> RetrievalResult:
        """This claim read as the block showing `share` reports it."""
        return self.ended_by("claims_rows") if share in self.cut else self

    def ended_by(self, *reasons: str | None) -> RetrievalResult:
        """This read when it also ended for `reasons`. Where it is merely full it stays ok; that it
        found nothing is told only where it looked through everything."""
        if self.status == "unavailable":
            return self
        limits, cause = told_apart((*self.limits, self.cause, *reasons))
        short = cause or (limits and not self.rows)
        return replace(self, limits=limits, cause=cause, status=(
            "partial" if short else "ok" if self.rows else "nothing_found"))


@dataclass(frozen=True, slots=True)
class Candidates:
    ids: tuple[str, ...] = ()
    #: Why these are not all, as `told_apart` takes them.
    reasons: tuple[str, ...] = ()
    cut: frozenset[ClaimShare] = frozenset()


@dataclass(frozen=True, slots=True)
class FreshCandidates:
    links: tuple[tuple[str, str], ...] = ()
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SearchMatches:
    ids: tuple[str, ...]
    exact_count: int | None
    exact_complete: bool
    count_complete: bool
    raw_fallback: bool
    unavailable_inputs: bool = False
    #: Rows alike in meaning that no word matched: near, and no answer until whoever asked says so.
    near: tuple[str, ...] = ()
    #: Why these are not all, as `told_apart` takes them.
    reasons: tuple[str, ...] = ()


#: The newest of what is settled, or of the deeds, was not read, or how often a plan came due.
SETTLED_UNREAD, DEEDS_UNREAD = "settled_read_unavailable", "deed_read_unavailable"
OCCURRENCES_UNREAD = "occurrences_unavailable"

#: Causes of an unavailable read that say who may read could not be told, not that nobody may.
ACCESS_UNREAD = frozenset({"access_view_unavailable", "anchor_identity_unavailable"})


class RetrievalUnavailableError(Exception):
    """The scope or a required graph read could not be obtained."""


class ScopedGraph(Protocol):
    @property
    def left_out(self) -> str | None:
        """Why something that could be for the readers was left out so far, if it was."""

    async def search_matches(
        self, request: RetrievalAnchors, vector: Awaitable[list[float]] | None,
    ) -> SearchMatches: ...

    async def recent_settled(self) -> Candidates: ...

    async def recent_deeds(self) -> Candidates: ...

    async def claim_seeds(self, subjects: tuple[str, ...]) -> Candidates: ...

    async def resolve_exact_seeds(self, graph_ids: tuple[str, ...]) -> Candidates: ...

    async def lexical(self, query: str) -> Candidates: ...

    async def vector(self, vector: list[float]) -> Candidates: ...

    async def walk_frontier(
        self, frontier: tuple[str, ...], seen: frozenset[str],
    ) -> Mapping[str, Candidates]: ...

    async def fresh_items(self, distances: Mapping[str, int]) -> FreshCandidates: ...

    async def load(
        self, distances: Mapping[str, int], already_shown: frozenset[str],
    ) -> tuple[RetrievedRow, ...]: ...


class RetrievalReader(Protocol):
    def open_retrieval(
        self, room: ReadingRoom, concerns: frozenset[str], as_of: datetime | None,
        bounds: RetrievalBounds, now: datetime, *, held: ReaderAuthority | None = None,
        follows_links: bool = False,
    ) -> AbstractAsyncContextManager[ScopedGraph]: ...
