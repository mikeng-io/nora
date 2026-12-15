"""Resolved input references and the reading scope of a cognition pass."""

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal

from nora.domain.blocks import ContextBlock
from nora.domain.blocks import assemble as render_blocks
from nora.domain.graph_stimuli import GraphStimulus
from nora.memory.domain.proactive import ConditionWitness
from nora.memory.domain.retrieval import ReadingRoom, RetrievalStatus


@dataclass(frozen=True, slots=True)
class PassScope:
    room: ReadingRoom
    unit: str
    as_of: datetime | None = None
    concerns: frozenset[str] = frozenset()
    nora_name: str = "Nora"
    unit_name: str | None = None
    anchor_failure: str | None = None
    show_nora_profile: bool = True
    read_deadline: float | None = None  # Event-loop time of the enclosing graph read.


@dataclass(frozen=True, slots=True)
class AnchorItem:
    id: str | None
    text: str
    people: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CalledInput:
    item: AnchorItem
    quotes: str | None = None


@dataclass(frozen=True, slots=True)
class AmbientInput:
    items: tuple[AnchorItem, ...]


@dataclass(frozen=True, slots=True)
class ProactiveInput:
    intention: str | None
    event: AnchorItem | None = None
    eligible_at: datetime | None = None
    witness: ConditionWitness | None = None


@dataclass(frozen=True, slots=True)
class WakeInput:
    stimuli: tuple[GraphStimulus, ...]
    transcript_claims: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class DebriefInput:
    items: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ReviewTarget:
    graph_id: str
    revision: datetime
    origin_room: str | None
    part: Literal["guess", "lesson"]


@dataclass(frozen=True, slots=True)
class ReviewCursor:
    target: tuple[int, str]


@dataclass(frozen=True, slots=True)
class ReviewInput:
    lessons: tuple[str, ...] = ()
    after: ReviewCursor | None = None
    guesses: tuple[str, ...] | None = None


PassInput = CalledInput | AmbientInput | ProactiveInput | WakeInput | DebriefInput | ReviewInput


@dataclass(frozen=True, slots=True)
class AssembledPass:
    blocks: tuple[ContextBlock, ...]
    status: RetrievalStatus
    cause: str | None
    shown: frozenset[str] = frozenset()
    intention_visible: bool = True
    observed: tuple[tuple[str, str], ...] = ()
    agenda_stimuli: tuple[str, ...] = ()
    review_due: tuple[tuple[str, datetime], ...] = ()
    review_next: ReviewCursor | None = None
    shown_exclusions: frozenset[str] = frozenset()

    def render(self) -> str:
        return render_blocks(tuple(replace(block, order=i) for i, block in enumerate(self.blocks)))
