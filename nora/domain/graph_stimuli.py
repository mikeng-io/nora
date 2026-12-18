"""Durable references to changes in the Cognitive Graph."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, get_args

from nora.domain.source_coverage import CoverageReference

StimulusKind = Literal[
    "new_item", "strong_cue", "failed_act", "dependency", "aggregate_crossing",
    "intention_due", "review_time", "valid_to", "deadline",
    "watched_source_changed", "absence", "verdict", "presence_change", "leftovers",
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
    coverage: CoverageReference | None = None

    @property
    def item_refs(self) -> tuple[str, ...]:
        """The pass's other items, carried alongside its primary graph reference."""
        return self.dependents if self.kind == "leftovers" else ()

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
