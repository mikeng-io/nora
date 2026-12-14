"""Gatherings and RSVPs own no reminders. Clear reminder_id because scheduling is independent.
Resolve venue details once at write time, omitting private coordinates and checking opening
status live because it quickly goes stale.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable
from uuid import UUID

from nora.domain.lineage import CONFIDENCES, Lineage, LineageEntry, message, unresolved
from nora.domain.reminders import ensure_utc

#: Only fields with stated reasoning carry a mode from the event vocabulary.
EVENT_FIELD_MODES: frozenset[str] = frozenset({"told", "deduced", "abduced"})

#: The confidence vocabulary, identical to every other tier's and reused
#: rather than restated (`nora.domain.lineage.CONFIDENCES`).
EVENT_FIELD_CONFIDENCES: frozenset[str] = frozenset(CONFIDENCES)

#: The parts of an event a citation, a lineage section and a stated
#: reasoning each attach to. One vocabulary for all three: `Gathering.lineage` is keyed
#: by it, `citation.part` holds it, `FieldMeta.field` names it.
EVENT_PARTS: tuple[str, ...] = ("what", "start", "end", "place", "people", "status")

#: What a citation names: a Record message (`cited` is its id, as text) or a
#: Rollup row (`cited` is `nora.domain.note_body.rollup_key`'s text).
CITED_MESSAGE = "message"
CITED_ROLLUP = "rollup"

#: Keep event lifecycle states closed.
class GatheringStatus(StrEnum):
    STAGED = "staged"
    PROPOSED = "proposed"
    CONFIRMED = "confirmed"
    HAPPENED = "happened"
    CANCELLED = "cancelled"
    LAPSED = "lapsed"
    EVICTED = "evicted"


class RSVPResponse(StrEnum):
    YES = "yes"
    NO = "no"
    MAYBE = "maybe"


#: The statuses an event may still be revised out of (every one before
#: `happened`): what a Cognition session may move, and what it is shown.
OPEN_STATUSES: frozenset[GatheringStatus] = frozenset({
    GatheringStatus.STAGED, GatheringStatus.PROPOSED, GatheringStatus.CONFIRMED,
})


class DuplicateGatheringError(Exception):
    """Raised by `GatheringStore.create` on a primary-key collision — mirrors
    `DuplicateReminderError`'s shape so callers handle both the same way."""

    def __init__(self, event_id: UUID) -> None:
        super().__init__(f"event {event_id} already exists")
        self.event_id = event_id


class InvalidEventFieldModeError(Exception):
    """Raised when a field's reasoning or confidence is not one the tier
    allows. `field` names which of `field_meta`'s keys failed;
    `value` is what was rejected."""

    def __init__(self, field_name: str, value: str) -> None:
        super().__init__(f"{field_name}: {value!r} is not an event field mode")
        self.field = field_name
        self.value = value


class StaleEventRevisionError(Exception):
    """An event write used a stale base revision. Carries the current row."""

    def __init__(self, event_id: UUID, current: Gathering) -> None:
        super().__init__(f"event {event_id}: base_revision_id is stale")
        self.event_id = event_id
        self.current = current


def validate_event_field_mode(mode: str | None) -> None:
    """`None` ("not stated") always passes; anything else must be one of
    `EVENT_FIELD_MODES`."""
    if mode is not None and mode not in EVENT_FIELD_MODES:
        raise InvalidEventFieldModeError("reasoning", mode)


def validate_event_field_confidence(confidence: str | None) -> None:
    if confidence is not None and confidence not in EVENT_FIELD_CONFIDENCES:
        raise InvalidEventFieldModeError("confidence", confidence)


@dataclass(frozen=True, slots=True)
class FieldMeta:
    """Per-field reasoning, confidence and observation time. None means unstated."""

    field: str
    reasoning: str | None = None
    confidence: str | None = None
    as_of: int | None = None

    def __post_init__(self) -> None:
        if self.field not in EVENT_PARTS:
            raise InvalidEventFieldModeError("field", self.field)
        validate_event_field_mode(self.reasoning)
        validate_event_field_confidence(self.confidence)


def field_mode(event: Gathering, part: str) -> str | None:
    """Prefer the field's reasoning because a row-wide inference may differ. Fall back to the
    row, then None.
    """
    for m in event.field_meta:
        if m.field == part:
            return m.reasoning
    return event.reasoning


def render_field(event: Gathering, part: str, value: str) -> str:
    """Phrase abductions as questions regardless of confidence. Agreement with Nora's guess
    alone cannot change its stored mode.
    """
    if field_mode(event, part) == "abduced":
        return f"{part}: {value}? (a guess to check, not a fact)"
    return f"{part}: {value}"


def merge_field_meta(
    held: Sequence[FieldMeta], stated: Sequence[FieldMeta],
) -> tuple[FieldMeta, ...]:
    """`held` with every field `stated` restates replaced, in `EVENT_PARTS`
    order: a write that moves the place says how the place was reached and
    leaves what it says of the time alone."""
    merged = {m.field: m for m in held}
    merged.update({m.field: m for m in stated})
    return tuple(merged[f] for f in EVENT_PARTS if f in merged)


def field_meta_to_json(meta: Sequence[FieldMeta]) -> dict[str, dict[str, object]]:
    """The `field_meta` column's value: field name to what it states."""
    return {
        m.field: {"reasoning": m.reasoning, "confidence": m.confidence, "as_of": m.as_of}
        for m in meta
    }


def field_meta_from_json(raw: object) -> tuple[FieldMeta, ...]:
    """Tolerant of an absent column or a bad entry: anything that
    is not a known field with allowed values reads as not stated (`None`
    states nothing), never as an exception that takes a read down."""
    if not isinstance(raw, Mapping):
        return ()
    out: list[FieldMeta] = []
    for name in EVENT_PARTS:
        entry = raw.get(name)
        if not isinstance(entry, Mapping):
            continue
        mode, level, at = entry.get("reasoning"), entry.get("confidence"), entry.get("as_of")
        try:
            out.append(FieldMeta(
                field=name,
                reasoning=mode if isinstance(mode, str) else None,
                confidence=level if isinstance(level, str) else None,
                as_of=at if isinstance(at, int) and not isinstance(at, bool) else None,
            ))
        except InvalidEventFieldModeError:
            out.append(FieldMeta(field=name))
    return tuple(out)


@dataclass(frozen=True, slots=True)
class EventCitation:
    """One edge a write leaves in `citation`: `ref` (a message id as text, or
    a Rollup key) supports `part` of the event."""

    part: str
    store: str
    ref: str

    def __post_init__(self) -> None:
        if self.part not in EVENT_PARTS:
            raise InvalidEventFieldModeError("part", self.part)
        if self.store not in (CITED_MESSAGE, CITED_ROLLUP) or not self.ref.strip():
            raise InvalidEventFieldModeError("citation", f"{self.store}:{self.ref}")


@dataclass(frozen=True, slots=True)
class EventEvidence:
    """Code derives provenance from citations and room. Replace lineage only for fields stated
    in this write so untouched fields retain their restrictions.
    """

    parts: frozenset[str]
    citations: tuple[EventCitation, ...] = ()
    room: str | None = None

    def __post_init__(self) -> None:
        for part in self.parts:
            if part not in EVENT_PARTS:
                raise InvalidEventFieldModeError("part", part)


def event_lineage(
    held: Lineage, evidence: EventEvidence, *, message_rooms: Mapping[int, str],
    rollup_lineages: Mapping[str, Lineage | None], origin: str | None,
) -> Lineage:
    """Replace lineage only for restated fields. Unresolved citations or absent evidence
    restrict the field to its origin. An empty section would hide the reason for denial.
    """
    sections: dict[str, list[LineageEntry]] = {n: list(e) for n, e in held.sections}
    for part in evidence.parts:
        entries: list[LineageEntry] = []
        for c in evidence.citations:
            if c.part != part:
                continue
            if c.store == CITED_MESSAGE:
                room = message_rooms.get(int(c.ref)) if c.ref.isdigit() else None
                entries.append(message(room) if room else unresolved(origin))
                continue
            row = rollup_lineages.get(c.ref)
            reached = [] if row is None else [e for _, es in row.sections for e in es]
            entries.extend(reached or [unresolved(origin)])
        if evidence.room:
            entries.append(message(evidence.room))
        sections[part] = entries or [unresolved(origin)]
    return Lineage.of(sections)


def event_citations(
    held: Mapping[str, Iterable[str]], evidence: EventEvidence,
) -> dict[str, tuple[str, ...]]:
    """Replace citations alongside lineage for each restated field. Retain both for untouched
    fields.
    """
    sections = {p: tuple(r) for p, r in held.items()}
    for part in evidence.parts:
        refs = tuple(
            c.ref if c.store == CITED_MESSAGE else f"rollup({c.ref})"
            for c in evidence.citations
            if c.part == part
        )
        if refs:
            sections[part] = refs
        else:
            sections.pop(part, None)
    return sections


@dataclass(frozen=True, slots=True)
class Gathering:
    id: UUID
    conversation_id: str
    title: str
    created_by: str  # person_id
    when: datetime | None
    venue_text: str | None
    venue_place_id: str | None
    venue_name: str | None
    venue_address: str | None
    venue_rating: float | None
    venue_price_level: str
    venue_maps_url: str | None
    venue_resolved_at: datetime | None
    status: GatheringStatus
    reminder_id: UUID | None
    created_at: datetime
    #: Unit-wide; the origin room is kept in `conversation_id`. Empty string
    #: until a caller resolves one (the tool layer's `_unit()`), matching
    #: `note`'s own "no unit means unavailable" convention rather than raising.
    unit_id: str = ""
    #: Quarantine rows missing a platform because current policy cannot prove ownership at write
    #: time.
    platform: str = ""
    #: The dated thing's end, alongside `when` as its start.
    end: datetime | None = None
    #: Who is coming — deduced or abduced from co-location/RSVPs, or told.
    #: Distinct from `RSVP`: an RSVP is a person's OWN stated response; this
    #: is the event's field, cognition's to revise on evidence nobody stated.
    people: tuple[str, ...] = ()
    #: Row-wide judgments are optional. Section lineage by field because disclosure can differ
    #: within an event.
    reasoning: str | None = None
    confidence: str | None = None
    lineage: Lineage = field(default_factory=Lineage)
    as_of: int | None = None
    exclude_persons: tuple[str, ...] = ()
    #: The current `EventRevision.id` (the compare-and-swap cache); `None` only
    #: before the first revision is written.
    head_revision_id: UUID | None = None
    #: Keep field judgments in EVENT_PARTS order. Row-level judgments cover the whole event.
    field_meta: tuple[FieldMeta, ...] = ()
    #: The areas the resolved venue lies in (`nora.domain.ports.PlaceArea`),
    #: resolved with it from Google's address components (migration
    #: `0118_place_area`); the memory index's `located_in` chain.
    venue_district: str | None = None
    venue_city: str | None = None

    def __post_init__(self) -> None:
        validate_event_field_mode(self.reasoning)
        validate_event_field_confidence(self.confidence)


@dataclass(frozen=True, slots=True)
class EventRevision:
    """Each revision holds the full snapshot. The mutable head is only a compare-and-swap cache."""

    id: UUID
    event_id: UUID
    parent_revision_id: UUID | None
    status: GatheringStatus
    title: str
    when: datetime | None
    end: datetime | None
    venue_text: str | None
    venue_place_id: str | None
    venue_name: str | None
    venue_address: str | None
    venue_rating: float | None
    venue_price_level: str
    venue_maps_url: str | None
    people: tuple[str, ...]
    reasoning: str | None
    confidence: str | None
    lineage: Lineage
    as_of: int | None
    #: The `Plan`/`Open`/`Happened` Markdown body. `None` until a write verb
    #: composes one; never required.
    body: str | None
    #: "tag" for the tag path, else the adaptor name that wrote it.
    written_by: str
    written_at: datetime
    field_meta: tuple[FieldMeta, ...] = ()
    #: The head's venue areas, snapshotted like its other venue fields.
    venue_district: str | None = None
    venue_city: str | None = None
    #: The citation fold (`event_citations`): each part's refs in the
    #: citations-column spelling. `None` on a row written before the column
    #: existed — unknown, so it projects nothing.
    citations: Mapping[str, tuple[str, ...]] | None = None


@dataclass(frozen=True, slots=True)
class RSVP:
    event_id: UUID
    person_id: str
    response: RSVPResponse
    responded_at: datetime


def still_open_gatherings(
    events: Sequence[Gathering], *, now: datetime,
) -> list[Gathering]:
    """Keep unscheduled and future events from an already filtered list of proposals."""
    return [e for e in events if e.when is None or e.when >= now]


#: Policy identifies the viewer's room but cannot establish ownership of stored events.
RoomClaims = Mapping[str, frozenset[tuple[str, str]]]


def event_in_scope(
    event: Gathering, *, unit_id: str, conversation_id: str,
    platform: str | None = None,
) -> bool:
    """Match the stored unit even when empty. Quarantine empty platforms because rooms can move
    and ownership cannot be inferred. A caller's platform=None selects the whole unit.
    """
    if event.conversation_id != conversation_id:
        return False
    if not event.platform:
        # No durable platform owner: unresolved historical row, quarantined.
        return False
    if event.unit_id != unit_id:
        return False
    if platform is None:
        return True
    return event.platform == platform


@runtime_checkable
class GatheringStore(Protocol):
    async def get(self, event_id: UUID) -> Gathering | None:
        """The row as stored."""

    async def list_for_conversation(
        self, *, conversation_id: str, status: GatheringStatus | None = None,
        unit_id: str = "", platform: str | None = None,
    ) -> Sequence[Gathering]:
        """Select events by persisted owner. Never admit rows missing a platform, even when the
        query omits that filter.
        """

    async def list_for_person(
        self, *, person_id: str, conversation_ids: Collection[str] = (),
    ) -> Sequence[Gathering]:
        """Every event `person_id` created or RSVP'd to, and every event held in
        one of `conversation_ids` (the rooms they are a member of)."""

    async def update(
        self, event: Gathering, *, base_revision_id: UUID | None = None,
        evidence: EventEvidence | None = None, receipt: Any = None,
    ) -> Gathering: ...

    async def rsvps_for(self, event_id: UUID) -> Sequence[RSVP]: ...

    async def revisions_for(self, event_id: UUID) -> Sequence[EventRevision]: ...

    async def aclose(self) -> None: ...


def normalise_gathering(event: Gathering) -> Gathering:
    """`ensure_utc` over every one of an event's datetimes — the port's
    rule, in one place, exactly matching `normalise_reminder`'s shape."""
    from dataclasses import replace

    return replace(
        event,
        when=(
            None if event.when is None
            else ensure_utc(event.when, field="when")
        ),
        end=(
            None if event.end is None
            else ensure_utc(event.end, field="end")
        ),
        venue_resolved_at=(
            None if event.venue_resolved_at is None
            else ensure_utc(event.venue_resolved_at, field="venue_resolved_at")
        ),
        created_at=ensure_utc(event.created_at, field="created_at"),
    )
