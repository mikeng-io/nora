"""Share index vocabularies across schema, projection and metrics because adding node kinds or
relations requires a schema change.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, NamedTuple, Protocol, get_args

from nora.domain.memory_item import is_location_fact

__all__ = [
    "ATTACHMENT_KINDS",
    "EMBEDDED_KINDS",
    "EMBED_INPUTS",
    "EMBED_OUTCOMES",
    "EPISODE_KINDS",
    "HUB_KINDS",
    "KINDS_BY_CATEGORY",
    "MEMORY_KINDS",
    "NODE_KINDS",
    "NODE_STATES",
    "PERSON_RELATIONS",
    "PERSON_SCOPED_KINDS",
    "PRESENCE_KINDS",
    "PROJECTION_OUTCOMES",
    "RELATIONS",
    "SEARCH_STATUSES",
    "SOCIAL_KINDS",
    "EmbedInput",
    "EmbedOutcome",
    "ExactTerm",
    "IndexState",
    "IndexedNode",
    "MemoryFilter",
    "MemoryIndexRead",
    "MemoryKind",
    "MemoryScope",
    "Neighbour",
    "NodeKind",
    "ProjectionOutcome",
    "QueryEmbedder",
    "Relation",
    "SearchStatus",
    "Seed",
    "embeds_bytes",
    "exact_holds",
    "exact_pattern",
    "in_scope",
    "is_latin",
    "narrowed",
    "nothing_to_embed",
    "place_named",
    "social_label",
]

#: Attachments derive scope from their messages. Keep independently sourced media distinct.
NodeKind = Literal[
    "message", "media", "note", "memo", "event", "lesson", "character",
    "outing", "stay", "trip", "person", "room", "unit", "nora", "place",
    "social", "social_media", "social_location", "profile_line",
]
NODE_KINDS: tuple[str, ...] = get_args(NodeKind)

#: Only directly reached entity hubs may lack scope because every other node needs its own
#: disclosure check.
HUB_KINDS: tuple[str, ...] = ("person", "room", "unit", "nora", "place")

#: The closed set of edge relations.
Relation = Literal[
    "authored_by", "in_room", "shared_by", "attached_to", "during", "about",
    "cites", "supersedes", "tracks", "closes_into", "leaves_behind",
    "draws_on", "informed_by", "disputes", "feedback_on", "depicts",
    "mentions", "located_in", "outcome_of",
]
RELATIONS: tuple[str, ...] = get_args(Relation)

NODE_STATES: tuple[str, ...] = ("live", "retired", "superseded")

#: Exclude hubs from seeds and lexical-only episodes from embedding.
EMBEDDED_KINDS: tuple[str, ...] = (
    "message", "media", "note", "memo", "event", "lesson", "character",
    "social", "social_media", "social_location", "profile_line",
)

#: The kinds that are one medium, keyed by the `sha256` of its bytes: an
#: attachment and a social item's medium. An image of either is embedded
#: from its bytes (`embeds_bytes`), and a reading of those bytes is its text.
ATTACHMENT_KINDS: tuple[str, ...] = ("media", "social_media")

#: The social stream's kinds (docs/design/cognition/loop.md). A person's
#: `social = false` (`identity.toml`) keeps every one of theirs out of every
#: read (`MemoryScope.social_off`), including those recorded before the switch.
SOCIAL_KINDS: tuple[str, ...] = ("social", "social_media", "social_location")

#: An unavailable provider stops the tick. Failures back off the node and also count given_up at
#: the retry limit. Only changed input or cleared vectors can revive it.
EmbedOutcome = Literal["ok", "unavailable", "rejected", "empty", "error", "given_up"]
EMBED_OUTCOMES: tuple[str, ...] = get_args(EmbedOutcome)

#: What a node's vector, or its last failed attempt, was made from
#: (`memory_node.embed_input`): its `text`, or the `bytes` its `sha256` names.
#: A change to that input, and only that input, clears the vector.
EmbedInput = Literal["text", "bytes"]
EMBED_INPUTS: tuple[str, ...] = get_args(EmbedInput)


def embeds_bytes(media_type: str) -> bool:
    """Whether an attachment of `media_type` is embedded from its bytes
    rather than its reading: an image, a sticker or a GIF is; a
    video, a voice note or a document is embedded from its reading's text."""
    return media_type.strip().lower().startswith("image/")


#: Preserve source writes on projection failure. A failed retry enqueue requires a rebuild to
#: recover.
ProjectionOutcome = Literal["ok", "queued", "lost"]
PROJECTION_OUTCOMES: tuple[str, ...] = get_args(ProjectionOutcome)


# --- the read ----------------------------------------------------------------

#: A vector backlog makes results partial because missing coverage cannot prove absence. Errors
#: mean unavailable.
SearchStatus = Literal["ok", "nothing_found", "partial", "unavailable"]
SEARCH_STATUSES: tuple[str, ...] = get_args(SearchStatus)

#: Require presence disclosure checks for each episode.
EPISODE_KINDS: tuple[str, ...] = ("outing", "stay", "trip")

#: Scope personal social data by author because it has no unit or room.
PERSON_SCOPED_KINDS: tuple[str, ...] = (
    "stay", "trip", "social", "social_media", "social_location",
)

#: Require presence permission for every person because location evidence can disclose several
#: people.
PRESENCE_KINDS: tuple[str, ...] = (*EPISODE_KINDS, "social_location")


#: Group search kinds by the question a person asks, independent of storage layout.
MemoryKind = Literal["messages", "media", "notes", "events", "places"]
MEMORY_KINDS: tuple[str, ...] = get_args(MemoryKind)
KINDS_BY_CATEGORY: Mapping[str, tuple[str, ...]] = {
    "messages": ("message",),
    "media": ("media", "social", "social_media", "social_location"),
    "notes": ("note", "memo", "lesson", "character"),
    "events": ("event",),
    "places": ("outing", "stay", "trip"),
}

#: Follow only relations that establish the named person's connection to a result.
PERSON_RELATIONS: tuple[str, ...] = ("about", "authored_by", "shared_by", "mentions")


@dataclass(frozen=True, slots=True)
class MemoryFilter:
    """Apply question filters inside each scoped scan so irrelevant rows cannot displace valid
    matches before limiting.
    """

    kinds: tuple[str, ...] = ()
    since_ms: int | None = None
    until_ms: int | None = None
    person: str | None = None


@dataclass(frozen=True, slots=True)
class MemoryScope:
    """Compute visibility from live policy for each read. Enforce required and excluded people
    alongside unit and room boundaries.
    """

    units: tuple[str, ...]
    rooms: tuple[str, ...]
    listed_here: frozenset[str]
    people_here: frozenset[str]
    exclude_strict: bool
    presence_persons: frozenset[str]
    room_persons: Mapping[str, frozenset[str]] = field(default_factory=dict)
    only: MemoryFilter | None = None
    # Required, keyword-only and with no default: a scope that forgot the
    # opt-outs would read them all (fail open), so every builder must say.
    social_off: frozenset[str] = field(kw_only=True)
    # Read-time rollback also hides nodes projected by an earlier live rebuild.
    profile_render: bool = False

    def rooms_listing(self, person: str) -> tuple[str, ...]:
        """The scope's rooms that list `person`, for the listed-room rule."""
        return tuple(sorted(r for r, ps in self.room_persons.items() if person in ps))


@dataclass(frozen=True, slots=True)
class IndexedNode:
    """One `memory_node` row as a read returns it: a pointer and what is
    needed to find and show it, with canonical typed facts hydrated at read time."""

    kind: str
    source_id: str
    text: str = ""
    at_ms: int | None = None
    unit: str | None = None
    origin_room: str | None = None
    persons: tuple[str, ...] = ()
    exclude_persons: tuple[str, ...] = ()
    lineage: Any = None
    sha256: str | None = None
    state: str = "live"
    # Canonical typed truth is read from Profile, never reconstructed from prose.
    identity_fact: Mapping[str, Any] | None = None
    location: bool = False
    named_persons: frozenset[str] = frozenset()
    location_subjects: tuple[str, ...] = ()

    @property
    def key(self) -> tuple[str, str]:
        return (self.kind, self.source_id)

    @property
    def is_hub(self) -> bool:
        return self.kind in HUB_KINDS


@dataclass(frozen=True, slots=True)
class Seed:
    """A scored search seed. Use cosine similarity for exact matches after pinned results only
    when the vector matches the requested model.
    """

    node: IndexedNode
    score: float
    near: float | None = None


@dataclass(frozen=True, slots=True)
class Neighbour:
    """`node`, reached from the frontier node `via` along `rel`: `outgoing`
    when the edge is `via -rel-> node`, else `node -rel-> via`."""

    via: tuple[str, str]
    rel: str
    outgoing: bool
    node: IndexedNode


@dataclass(frozen=True, slots=True)
class IndexState:
    """Exclude fresh and abandoned work from backlog because fresh work is expected and
    abandoned work awaits no retry. Lexical search covers both. Empty inputs await changes
    outside vector totals.
    """

    status: str
    queue: int
    embedded: int = 0
    unembedded: int = 0
    given_up: int = 0
    fresh: int = 0


# --- exact seeds -------------------------------------------------------------

#: Require Latin word boundaries so names cannot match inside handles or ids.
_WORDISH = "A-Za-z0-9_\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u024f"
#: The highest code point of a Latin term (Latin Extended-B ends at U+024F).
_LATIN_MAX = 0x24F


class ExactTerm(NamedTuple):
    """One exact reference. `cased` for a person's name, which
    matches only as written (`Will` is not `will`); a URL, a handle or an id
    matches in any case."""

    text: str
    cased: bool = False


def is_latin(term: str) -> bool:
    """Whether `term` is written in Latin script only (ASCII or accented
    Latin), so it matches as a whole word; any other script (Chinese writes
    no spaces between words) matches as a substring."""
    return all(ord(c) <= _LATIN_MAX for c in term)


def exact_holds(term: str, text: str, *, cased: bool = False) -> bool:
    """Match Latin terms as whole words to avoid partial names. Chinese terms can occur inside
    continuous text.
    """
    if not term:
        return False
    if is_latin(term):
        flags = 0 if cased else re.IGNORECASE
        return re.search(exact_pattern(term), text, flags) is not None
    return term in text if cased else term.lower() in text.lower()


def exact_pattern(term: str) -> str:
    """`exact_holds`' Latin rule as a Postgres regular expression (ARE: the
    same look-arounds, and `re.escape` only escapes punctuation, which ARE
    reads as the literal character)."""
    return f"(?<![{_WORDISH}]){re.escape(term)}(?![{_WORDISH}])"


#: The shortest part of a place's name that counts as naming it, by script:
#: one Chinese character names nothing (`中`), nor do two Latin letters
#: (`MK`, which a word like `mk2` or an initialism in passing would hold).
_PLACE_NAME_MIN = 2
_PLACE_NAME_MIN_LATIN = 3


def place_named(name: str, query: str) -> bool:
    """Match a place alias as a whole Latin phrase or Chinese substring, ignoring case."""
    return any(
        len(part) >= (_PLACE_NAME_MIN_LATIN if is_latin(part) else _PLACE_NAME_MIN)
        and exact_holds(part, query)
        for part in (p.strip() for p in name.split(" / "))
    )


#: How a social item's kind is said (instagram-adoption/social.md: «a story must be
#: SAID to be a story»).
_SOCIAL_KIND_WORDS: Mapping[str, str] = {
    "story_frame": "story", "post": "post", "reel": "reel", "thread_post": "post",
}


def nothing_to_embed(kind: str, text: str) -> bool:
    """Skip generic placeholders because identical vectors would crowd dense search. Keep them
    lexically searchable.
    """
    if not text.strip():
        return True
    return kind == "social" and not text.partition("\n")[2].strip()


def social_label(network: str, kind: str, *, collab: bool = False) -> str:
    """What a social item is, in a few words: `Instagram story`, `Instagram
    post, co-authored`. The first line of its node's text, so a search on
    «story» finds one and the answer says what it is."""
    label = f"{network.capitalize()} {_SOCIAL_KIND_WORDS.get(kind, kind.replace('_', ' '))}"
    return f"{label}, co-authored" if collab else label


def in_scope(node: IndexedNode, scope: MemoryScope) -> bool:
    """Mirror SQL visibility for ordinary nodes. Hubs lack independent scope and can only be
    reached through neighbors.
    """
    if node.kind in HUB_KINDS or node.state != "live":
        return False
    if node.kind == "profile_line" and not scope.profile_render:
        return False
    placed = (
        (node.unit is not None and node.unit in scope.units)
        or (node.origin_room is not None and node.origin_room in scope.rooms)
        or (
            node.unit is None and node.origin_room is None
            and node.kind in PERSON_SCOPED_KINDS
        )
    )
    if not placed:
        return False
    if not set(node.persons) <= scope.listed_here:
        return False
    if node.exclude_persons and (
        scope.exclude_strict or set(node.exclude_persons) & scope.people_here
    ):
        return False
    location = node.location or (node.identity_fact is not None and is_location_fact(
        node.identity_fact.get("key"), node.identity_fact.get("value")))
    if location:
        subjects = set(node.persons or node.location_subjects)
        if not subjects or not subjects <= scope.presence_persons:
            return False
    if node.kind in SOCIAL_KINDS and set(node.persons) & scope.social_off:
        return False
    return not (
        node.kind in PRESENCE_KINDS and not set(node.persons) <= scope.presence_persons
    )


def narrowed(node: IndexedNode, scope: MemoryScope, linked: Collection[str] = ()) -> bool:
    """Apply question filters alongside visibility, including person links supplied by the
    caller.
    """
    f = scope.only
    if f is None:
        return True
    if f.kinds and node.kind not in f.kinds:
        return False
    if f.since_ms is not None or f.until_ms is not None:
        if node.at_ms is None:
            return False
        if f.since_ms is not None and node.at_ms < f.since_ms:
            return False
        if f.until_ms is not None and node.at_ms > f.until_ms:
            return False
    if f.person is not None:
        if f.person not in scope.listed_here:
            return False
        if f.person not in node.persons and f.person not in linked:
            return False
        if node.origin_room is not None and node.origin_room not in scope.rooms_listing(
            f.person,
        ):
            return False
    return True


class QueryEmbedder(Protocol):
    """Embed queries as unit vectors with the model's search instruction. Raise on failure so
    lexical fallback can report partial results.
    """

    async def embed_query(self, text: str) -> list[float]:
        ...


class MemoryIndexRead(Protocol):
    """Apply scope and question filters within every read because filtering after a limit can
    hide eligible nodes.
    """

    async def seed(
        self, terms: Sequence[str], scope: MemoryScope, *, limit: int,
        unembedded_of: str | None = None,
    ) -> list[Seed]:
        """Rank visible non-hub text matches. Supplying a model restricts fallback to embeddable
        nodes missing that model's vector.
        """
        ...

    async def dense(
        self, vector: Sequence[float], scope: MemoryScope, *, model: str, limit: int,
    ) -> list[Seed]:
        """In-scope, non-hub nodes holding a vector of `model`, nearest to
        `vector` first, scored by their full-width cosine. A vector of any
        other model is never compared."""
        ...

    async def exact(
        self, terms: Sequence[ExactTerm], scope: MemoryScope, *, limit: int,
        vector: Sequence[float] | None = None, model: str | None = None,
    ) -> list[Seed]:
        """Rank literal hits by pinning, available model-specific cosine similarity and recency."""
        ...

    async def about(
        self, person_id: str, scope: MemoryScope, *, limit: int,
    ) -> list[IndexedNode]:
        """In-scope, non-hub nodes with an `about` edge to `person_id`, newest
        first: the exact-reference seeds of a named person."""
        ...

    async def media(
        self, sha256s: Sequence[str], scope: MemoryScope, *, limit: int,
    ) -> list[IndexedNode]:
        """In-scope nodes holding one of `sha256s` (the bytes of an attached
        picture, wherever it was shared before), newest first: the
        exact-reference seeds of the media a message carries."""
        ...

    async def places(self, query: str, *, limit: int) -> list[IndexedNode]:
        """Use named place hubs only to begin inward location walks because the hubs themselves
        have no readable scope.
        """
        ...

    async def neighbours(
        self, frontier: Sequence[tuple[str, str]], scope: MemoryScope,
    ) -> list[Neighbour]:
        """Every node one edge from a frontier node, in either direction,
        that exists (a dangling edge drops itself) and is in scope; a hub
        node is returned as a direct neighbour whatever its scope."""
        ...

    async def index_state(
        self, *, model: str | None = None, scope: MemoryScope | None = None,
        fresh_seconds: float = 0.0,
    ) -> IndexState:
        """Report scoped vector coverage for the requested model. A zero freshness window counts
        no waiting text as fresh.
        """
        ...
