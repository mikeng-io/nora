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
    language: str = ""  # What the people here write in, and her claims with them.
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
    about: str | None = None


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
class ReviewTarget:
    graph_id: str
    revision: datetime
    origin_room: str | None
    part: Literal["guess", "lesson", "skill"]


@dataclass(frozen=True, slots=True)
class ReviewCursor:
    target: tuple[int, str]


@dataclass(frozen=True, slots=True)
class ReviewInput:
    lessons: tuple[str, ...] = ()
    after: ReviewCursor | None = None
    guesses: tuple[str, ...] | None = None


PassInput = CalledInput | ProactiveInput | WakeInput | ReviewInput


def pass_query(data: PassInput) -> str:
    """The text a pass searches memory for: the message it is about, or nothing. A wake asks
    with the words of what came in, which its anchors read."""
    if isinstance(data, CalledInput):
        return data.item.text
    if isinstance(data, ProactiveInput) and data.event is not None:
        return data.event.text
    return ""


@dataclass(frozen=True, slots=True)
class AssembledPass:
    blocks: tuple[ContextBlock, ...]
    status: RetrievalStatus
    cause: str | None
    shown: frozenset[str] = frozenset()
    intention_visible: bool = True
    observed: tuple[tuple[str, str], ...] = ()
    agenda_stimuli: tuple[GraphStimulus, ...] = ()
    unreadable_stimuli: tuple[GraphStimulus, ...] = ()  # a wake's, outside its reading scope
    review_due: tuple[tuple[str, datetime], ...] = ()
    review_next: ReviewCursor | None = None
    witness_gone: bool = False
    access_unread: bool = False  # rights or membership could not be read, in whole or in part

    def render(self) -> str:
        return render_blocks(tuple(replace(block, order=i) for i, block in enumerate(self.blocks)))
