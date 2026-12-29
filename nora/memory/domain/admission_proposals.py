"""The model's proposal operations and the facts admission may use."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import TYPE_CHECKING, Any, ClassVar, Literal

from nora.domain.graph_registration import EXPOSURE_ORDER, SourceKind
from nora.domain.lineage import PORTAL, Lineage, split_room
from nora.domain.names import name_key
from nora.memory.domain.graph import Kind

if TYPE_CHECKING:
    from nora.memory.domain.events import Event, EventPlace, SetEvent

ExposureOrder = EXPOSURE_ORDER
Occasion = Literal[
    "called", "proactive", "live", "wake", "review", "operator", "recognition",
]


@dataclass(frozen=True, slots=True)
class SourceReference:
    kind: SourceKind
    value: str


@dataclass(frozen=True, slots=True)
class PassContext:
    unit: str
    room: str | None
    room_is_dm: bool
    occasion: Occasion
    writer: str
    pass_id: str
    trace: str
    model: str
    rev_code: str
    rev_instruction: str
    rev_skill: str
    rev_config: str
    rev_identity: str
    rev_policy: str
    clock: datetime | None = None  # a history pass writes at this time
    ceiling: datetime | None = None  # reads show nothing that happened after this
    asked: str | None = None  # the message a called pass answers
    answered: str | None = None  # the words of Nora's that message answers
    spoken: bool = False  # it answers a request of a live call

    def __post_init__(self) -> None:
        if self.room is not None and split_room(self.room)[0] is None:
            raise ValueError("a pass names its room with its platform")

    @property
    def portal_room(self) -> str | None:
        """The pass's room when it is a person's portal room."""
        return self.room if self.room and split_room(self.room)[0] == PORTAL else None

    def provenance(self) -> dict[str, str]:
        return {
            "writer": self.writer, "occasion": self.occasion, "pass": self.pass_id,
            "trace": self.trace, "model": self.model, "rev_code": self.rev_code,
            "rev_instruction": self.rev_instruction, "rev_skill": self.rev_skill,
            "rev_config": self.rev_config, "rev_identity": self.rev_identity,
            "rev_policy": self.rev_policy,
        }

    def stamp(self) -> dict[str, Any]:
        """What a row this pass writes holds of it, with the replay's time where it has one."""
        at = {} if self.clock is None else {"asserted_at": self.clock, "occurred_at": self.clock}
        return {**self.provenance(), **at}


@dataclass(frozen=True, slots=True)
class RoomReference:
    id: str
    unit: str
    is_dm: bool = False
    #: The policy's location flag for the room: whether it may be shown location rows.
    location: bool = False


@dataclass(frozen=True, slots=True)
class ResolvedReferences:
    rooms: Mapping[str, RoomReference | None]
    identities: Mapping[str, str | None]


@dataclass(frozen=True, slots=True)
class IdentityAuthor:
    id: str


@dataclass(frozen=True, slots=True)
class Condition:
    form: str
    value: object


@dataclass(frozen=True, slots=True)
class RowFacts:
    id: str
    kind: Kind
    basis: str
    state: str
    unit: str
    origin_room: str | None = None
    room_is_dm: bool = False
    identities: tuple[str | None, ...] = ()
    exposure: str = "external"
    lineage: Lineage = field(default_factory=Lineage)
    form: str | None = None
    trigger: object = None
    delivery_mode: str | None = None
    pointer_kind: str | None = None
    source: str | None = None
    author: IdentityAuthor | Literal["nora"] | None = None
    dependencies: tuple[str, ...] = ()
    source_ref: SourceReference | None = None
    fetched_url: str | None = None
    table: str | None = None
    evidence_at: datetime | None = None
    verdict_ending: str | None = None
    aimed_at_nora: bool = False
    #: Its author is an active member of the unit, as admission resolved it.
    author_member: bool = False
    pointer_ref: str | None = None
    part: str | None = None
    edge_type: str | None = None
    asserted_at: datetime | None = None
    window_end: datetime | None = None
    has_place_tag: bool = False
    #: False for an aggregate only an earlier build holds.
    current: bool = True
    output_kind: str | None = None
    deed_revision: int | None = None
    about_nora_only: bool = False
    #: The acquaintances it is linked to as what it is about, a plan too.
    about_acquaintances: frozenset[str] = frozenset()
    deadline: datetime | None = None
    drop_when_form: str | None = None
    drop_when: object = None
    date_moves: int = 0
    finished_job: bool = False
    #: What a message says, or an intention in every part.
    words: str | None = None
    on_nora_message: bool = False
    event: Event | None = None
    #: What an intention waits for or holds while.
    condition: Condition | None = None
    #: What a claim says beside its content, for a revision that does not say it again.
    parts: Mapping[str, object] = field(default_factory=dict)


def restricting_inputs(inputs: tuple[RowFacts, ...]) -> tuple[RowFacts, ...]:
    """The inputs a row takes its exposure from. A pointer entity names what the row is about; it
    is no evidence, so it restricts nothing, unless the row has nothing else."""
    return tuple(row for row in inputs if row.pointer_kind is None) or inputs


@dataclass(frozen=True, slots=True)
class Scope:
    unit: str
    origin_room: str | None = None
    identities: tuple[str, ...] = ()
    # None inherits the restrictions of the base and the evidence.
    exposure: str | None = "external"


@dataclass(frozen=True, slots=True, kw_only=True)
class Link:
    type: str
    source: str
    target: str
    basis: str
    reasoning: str | None = None
    confidence: str | None = None


@dataclass(frozen=True, slots=True)
class NamedEntity:
    """What a claim is about besides people, by what people here call it."""

    name: str
    aliases: tuple[str, ...] = ()
    same_as: str | None = None  # the shown entity that is the same thing
    cites: tuple[str, ...] = ()  # what a new one would rest on, as admission found it
    refused: bool = False  # it has no name, or its ID was not shown
    person: bool = False  # a member has the name
    held: tuple[str, ...] = ()  # what the version before links as this place
    quiet: bool = False  # a place that the version before had already, linked or not

    @property
    def keys(self) -> frozenset[str]:
        """What it may be found by, its other names too."""
        return frozenset(map(name_key, (self.name, *self.aliases)))


@dataclass(frozen=True, slots=True, kw_only=True)
class ProposalFields:
    id: str
    basis: str
    scope: Scope
    reasoning: str | None = None
    confidence: str | None = None
    citations: tuple[str, ...] = ()
    provenance: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True, kw_only=True)
class CreateClaim(ProposalFields):
    kind: ClassVar[Kind] = "claim"
    content: object
    part: str = "fact"
    grade: str | None = None
    reviewed_at: datetime | None = None
    prediction: str | None = None
    window_end: datetime | None = None
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    links: tuple[Link, ...] = ()
    replace_about: bool = False
    entities: tuple[NamedEntity, ...] = ()
    replace_entities: bool = False
    alike: Mapping[str, tuple[str, ...]] = field(default_factory=dict)  # held things like a name
    #: The parts beside the content. What the claim a revision replaces was called and said is not
    #: said of it.
    title: str | None = None
    summary: str | None = None
    attribute: str | None = None
    value: str | None = None
    #: Of what sort a situation is; `apart` when a plan says that it is another event than one held.
    sort: str | None = None
    #: The part of the day `valid_from` begins, while no hour is known.
    part_of_day: str | None = None
    #: Where a plan takes place.
    places: tuple[EventPlace, ...] = ()
    #: The day a situation has to be done by, and who owes it to whom: a person or `nora`.
    due: date | None = None
    owed_by: str | None = None
    owed_to: str | None = None
    #: When a fact comes back, as `comes_back` writes it.
    repeats: Mapping[str, object] | None = None
    #: The parts a revision says nothing about: see `revisions`.
    unnamed: frozenset[str] = frozenset()
    #: When it was told, where the operator only dates it. Any other writer tells it now.
    told_at: datetime | None = None
    apart: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class CreateEntity(ProposalFields):
    kind: ClassVar[Kind] = "entity"
    name: str
    aliases: tuple[str, ...] = ()
    pointer_kind: str | None = None
    pointer_ref: str | None = None
    links: tuple[Link, ...] = ()
    source_ref: SourceReference | None = None
    #: Somebody who is no member of the unit: an acquaintance.
    person: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class CreateIntention(ProposalFields):
    kind: ClassVar[Kind] = "intention"
    content: str
    owner: str
    owed_to: str
    form: str
    #: None only in a revision that keeps the condition its base holds.
    condition: Condition | None
    drop_when: Condition | None = None
    deadline: datetime | None = None
    review_time: datetime | None = None
    delivery_mode: str = "when_it_comes_up"
    trigger: object = None
    links: tuple[Link, ...] = ()
    rooms: tuple[str, ...] = ()
    replace_about: bool = False
    #: None says nothing of the event, so a revision keeps it.
    event: SetEvent | None = None
    #: Its tool asks for the weekday of a trigger's time, and this one was written without.
    without_weekday: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class AddEdge(ProposalFields):
    kind: ClassVar[Kind] = "edge"
    type: str
    source: str
    target: str


Create = CreateClaim | CreateEntity | CreateIntention | AddEdge


@dataclass(frozen=True, slots=True, kw_only=True)
class Revise:
    base: str
    replacement: Create


def fits_series(condition: Condition, trigger: object) -> bool:
    """A repeating achieve ends only by its own deliveries; untyped never does, so none stops on
    one."""
    if not isinstance(trigger, Mapping) or trigger.get("kind") != "time" \
            or not (recurrence := trigger.get("recurrence")):
        return True
    stops = isinstance(recurrence, Mapping) and recurrence.get("stop_after_delivery") is True
    value = condition.value
    return (condition.form == "untyped" and not stops) or (
        condition.form == "act_event" and isinstance(value, Mapping)
        and value.get("own_delivery") is True
    )


def keep_condition(proposal: Revise, base: RowFacts) -> Revise:
    """Fill a condition the revision left out with the one its base holds, where that still fits."""
    new, held = proposal.replacement, base.condition
    if (not isinstance(new, CreateIntention) or new.condition is not None or held is None
            or new.form != base.form
            or (new.form == "achieve" and not fits_series(held, new.trigger))):
        return proposal
    return replace(proposal, replacement=replace(new, condition=held))


@dataclass(frozen=True, slots=True, kw_only=True)
class Retire(ProposalFields):
    base: str
    ending: str | None = None
    expected_kind: Kind | None = None
    confirmed_by: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class CloseIntention(ProposalFields):
    witness: str


@dataclass(frozen=True, slots=True, kw_only=True)
class AnswerDeed(ProposalFields):
    deed_id: str
    revision: int
    written: tuple[str, ...] = ()
    dismissal_reason: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class MergeEntities(ProposalFields):
    source: str
    survivor: str


Proposal = Create | Revise | Retire | MergeEntities | CloseIntention | AnswerDeed
