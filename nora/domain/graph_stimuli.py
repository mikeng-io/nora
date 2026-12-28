"""Durable references to changes in the Cognitive Graph."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, get_args

from nora.domain.cues import Cue
from nora.domain.source_coverage import CoverageReference

StimulusKind = Literal[
    "new_item", "strong_cue", "failed_act", "dependency", "aggregate_crossing",
    "intention_due", "review_time", "valid_to", "deadline",
    "watched_source_changed", "absence", "verdict", "presence_change", "leftovers",
    "job_outcome",
]
STIMULUS_KINDS: tuple[str, ...] = get_args(StimulusKind)
REPLAY_ITEM_STIMULI = (
    "new_item", "strong_cue", "failed_act", "watched_source_changed", "presence_change",
)
#: The stimulus an item source's arrival raises when it is not a new item.
ITEM_STIMULUS: dict[str, StimulusKind] = {"presence_event": "presence_change"}
# The sources a history replay takes as inputs; a stimulus from any other source is unknown.
REPLAY_INPUT_SOURCES = frozenset({
    "activity_event",
    "messages", "message_edit", "message_reaction", "message_delete", "media_item",
    "social_item", "nora_act_outcome", "presence_event",
})

EmissionDisposition = Literal["ignore", "record_only", "ride_along", "ordinary", "urgent"]
#: What a source wake rule lets its stimuli do.
WakeDisposition = Literal["ride_along", "ordinary", "urgent_capable"]
#: What can hold back one source group that is ready to wake.
SourceBrake = Literal["source_cooldown", "daily_wake_cap"]
SOURCE_BRAKES: tuple[str, ...] = get_args(SourceBrake)

#: What a person authored. Each raises a stimulus whatever the configuration says.
PERSON_AUTHORED_SOURCES = frozenset({
    "messages", "message_edit", "message_reaction", "message_delete", "media_item",
    "dispute", "forget_request",
})
#: Feeds nobody addresses to Nora. A cue in one never makes it urgent.
PASSIVE_SOURCES = frozenset({
    "social_item", "social_item_count", "social_item_state", "social_poll", "activity_event",
})
#: A source absent here is recorded without a stimulus, so a new one cannot wake by omission.
DEFAULT_EMISSION: Mapping[str, EmissionDisposition] = {
    **dict.fromkeys(PERSON_AUTHORED_SOURCES, "ordinary"),
    "social_item": "ordinary", "social_item_count": "ordinary", "social_item_state": "ordinary",
    # A receipt that a feed was checked: new posts, counts and states arrive as their own items.
    "social_poll": "record_only", "platform_observation": "ordinary", "fetched_pages": "ordinary",
    "presence_event": "ordinary", "activity_event": "ordinary", "watch_result": "ordinary",
    "aggregate_crossing": "ride_along",
}
#: The event kind of a watch result whose intention has a condition delivery trigger.
WATCH_TRIGGERED = "triggered"
#: The event kind of a person's pick of an offer's option; the offer itself is an `offer`.
PICK_EVENT = "pick"
#: Fixed by what the event is, before any configuration: the trigger decides whether the change
#: makes its intention due, so it never also wakes reflection alone; an offer is Nora's own act.
FIXED_EMISSION: Mapping[tuple[str, str], EmissionDisposition] = {
    ("watch_result", WATCH_TRIGGERED): "ride_along",
    ("platform_observation", "offer"): "record_only",
}
#: Cues an event carries by what it is, whatever its words: a pick names the intention it answers.
EVENT_CUES: Mapping[tuple[str, str], tuple[Cue, ...]] = {
    ("platform_observation", PICK_EVENT): ("answers_offer",),
}


@dataclass(frozen=True, slots=True)
class EmissionPolicy:
    """Assign each observed event one disposition before any stimulus is written.

    `rules` maps `source` or `source:platform` to its declared event kinds.
    """

    rules: Mapping[str, Mapping[str, EmissionDisposition]] = field(default_factory=dict)

    def disposition(
        self, source: str, platform: str | None = None, event_kind: str | None = None,
        *, urgent: bool = False,
    ) -> EmissionDisposition:
        if (fixed := FIXED_EMISSION.get((source, event_kind or ""))) is not None:
            return fixed
        found = DEFAULT_EMISSION.get(source, "record_only")
        if event_kind is not None and source not in PERSON_AUTHORED_SOURCES:
            for table in (f"{source}:{platform}", source):
                if declared := self.rules.get(table, {}).get(event_kind):
                    found = declared
                    break
        if found in ("ordinary", "urgent"):
            return "urgent" if urgent and source not in PASSIVE_SOURCES else "ordinary"
        return found

    def stimulates(
        self, source: str, platform: str | None = None, event_kind: str | None = None,
    ) -> bool:
        return self.disposition(source, platform, event_kind) not in ("ignore", "record_only")

    def suppresses(self, source: str, platform: str | None, event_kind: str | None) -> bool:
        """Whether a stimulus an earlier policy raised would no longer be raised.

        A stimulus that names no event kind is withheld only when its source is declared silent.
        A failed act, a verdict or a clock names none, and its source is undeclared.
        """
        if event_kind is None:
            return DEFAULT_EMISSION.get(source) in ("ignore", "record_only")
        return not self.stimulates(source, platform, event_kind)


#: What new things a pass took up, in kinds that people know; `other` for what is none of them.
WakeKind = Literal[
    "message", "message_changed", "file", "post", "whereabouts", "activity", "room_changed",
    "own_act", "due", "job", "watched", "memory", "other",
]
_WAKE_KIND_OF_KIND: Mapping[str, WakeKind] = {
    **dict.fromkeys(("intention_due", "review_time", "valid_to", "deadline"), "due"),
    **dict.fromkeys(("failed_act", "leftovers"), "own_act"),
    **dict.fromkeys(("dependency", "aggregate_crossing", "verdict"), "memory"),
    **dict.fromkeys(("presence_change", "absence"), "whereabouts"),
    "watched_source_changed": "watched", "job_outcome": "job",
}
_WAKE_KIND_OF_SOURCE: Mapping[str, WakeKind] = {
    **dict.fromkeys(("message_edit", "message_reaction", "message_delete"), "message_changed"),
    **dict.fromkeys(("social_item", "social_item_count", "social_item_state"), "post"),
    **dict.fromkeys(("dispute", "forget_request"), "memory"),
    "messages": "message", "media_item": "file", "presence_event": "whereabouts",
    "activity_event": "activity", "nora_act_outcome": "own_act", "watch_result": "watched",
}
_WAKE_KIND_OF_OBSERVATION: Mapping[str | None, WakeKind] = {
    **dict.fromkeys(("reaction", "message_metadata"), "message_changed"),
    **dict.fromkeys(("room", "membership", "pin"), "room_changed"),
}

#: Prefixes the occurrence of the request an ended parent raises for each held child.
RECONSIDER_CHILDREN = "children"


@dataclass(frozen=True, slots=True)
class GraphStimulus:
    unit: str
    kind: StimulusKind
    graph_id: str
    eligible_at: datetime
    source: str
    room: str | None = None
    identity: str | None = None
    cues: tuple[str, ...] = ()
    revision_id: str | None = None
    dependents: tuple[str, ...] = ()
    occurrence: str = ""
    platform: str | None = None
    event_kind: str | None = None
    coverage: CoverageReference | None = None

    @property
    def policy_source(self) -> str:
        """The source wake policy names: every crossing is one source, whatever its table."""
        return self.kind if self.kind == "aggregate_crossing" else self.source

    @property
    def item_refs(self) -> tuple[str, ...]:
        """The rows shown with the primary reference: a pass's other items, or the children
        an ended parent leaves to reconsider."""
        if self.kind in ("leftovers", "job_outcome") or self.asks_children:
            return self.dependents
        return ()

    @property
    def asks_children(self) -> bool:
        return self.kind == "dependency" and self.occurrence.startswith(f"{RECONSIDER_CHILDREN}:")

    @property
    def urgent(self) -> bool:
        return self.kind == "strong_cue" or (
            self.kind == "leftovers" and "unresolved" in self.cues
        )

    def __post_init__(self) -> None:
        if not self.unit or not self.graph_id or not self.source:
            raise ValueError("stimulus requires a unit, graph id and source")
        if self.kind not in STIMULUS_KINDS or self.eligible_at.utcoffset() is None:
            raise ValueError("stimulus requires a declared kind and an aware instant")


def wake_kind(stimulus: GraphStimulus) -> WakeKind:
    """What it is about, by what it is and else by where it came from."""
    if (kind := _WAKE_KIND_OF_KIND.get(stimulus.kind)) is not None:
        return kind
    if stimulus.source == "platform_observation":
        return _WAKE_KIND_OF_OBSERVATION.get(stimulus.event_kind, "other")
    return _WAKE_KIND_OF_SOURCE.get(stimulus.source, "other")
