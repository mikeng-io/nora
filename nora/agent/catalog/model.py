from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, get_args

from nora.agent.link_owners import LinkInput

ToolClass = Literal[
    "look",
    "workspace",
    "shared_work",
    "noticed",
    "delegation",
    "people",
    "graph",
    "runtime",
]
TOOL_CLASSES: frozenset[str] = frozenset(get_args(ToolClass))


#: What a tool is about, as people see her tools grouped; `other` for what fits no group.
ToolGroup = Literal[
    "chat", "memory", "people", "places", "web", "social", "media", "music", "documents",
    "computer", "jobs", "other",
]


@dataclass(frozen=True)
class ForPeople:
    """A tool in words for the people she serves, in plain English and never shown to the model."""

    group: ToolGroup
    title: str
    #: What it does, in one sentence.
    does: str


@dataclass(frozen=True)
class NativeTool:
    """Keep budgets, tool class and terminal status together so no tool misses an access decision.
    Terminal defaults off to avoid truncating turns."""

    budget: int
    # Every tool declares one class by its most visible effect; no default so omissions fail fast.
    tool_class: ToolClass = field(kw_only=True)
    # Only looks may declare True: whether the tool can answer as of a past instant during replay.
    as_of: bool = False
    # Only looks may declare True: platforms that notify the subject, refused unless a person asked.
    reported_to_subject: bool = False
    # Only looks may declare True: it usually takes longer than a person waits in talk, so a live
    # pass leaves it to a call request.
    outlasts_talk: bool = False
    terminal: bool = False
    # None: no time dimension; False: the answer describes this instant and decays; True: it
    # accepts a target time.
    time_shiftable: bool | None = None
    # Built per pass from that pass's inputs (the `skills` tool, from its skill catalogue), never
    # by the registry: the registry budgets and declares it but builds no spec for it.
    per_pass: bool = False
    # Prefer the closest available source over open web results.
    source_tier: str | None = None
    # What people read of the tool (`system` `tools`); a tool without it is her own plumbing and is
    # told to nobody.
    for_people: ForPeople | None = field(default=None, kw_only=True)
    # The group of such plumbing; any other tool's is in its words for people.
    plumbing_of: ToolGroup | None = field(default=None, kw_only=True)
    # Do not cache results whose disclosure depends on the room or person at call time.
    cacheable: bool = False
    # Background research may look but cannot act outside the turn.
    read_only: bool = False
    # Declare effects, idempotency and retry together so replay accounts for a failed call's
    # possible effects.
    side_effect_state: str = "none"
    idempotency: str = "non_idempotent"
    retry: str = "never"
    # The adapter checks each returned value against this contract before exposing it to the model.
    output_contract: str | None = None
    # Description budgets are 80 tokens for basics, 160 with a constraint and 320 with distinct
    # outcomes.
    level: int | None = None
    # Declare link parameters so tool construction can route claimed links to their owners.
    link_inputs: tuple[LinkInput, ...] = ()
    # Occasions add resident schemas to the common set when tool loading is deferred.
    hot_on: frozenset[str] = frozenset()
    outside: bool = False
    # The room it ran in is its result's only disclosure boundary; any other tool records its
    # source's gates.
    room_disclosed: bool = False
    # Its answer is the same from every room of a unit, so a unit's reflection binds it once.
    same_from_any_room: bool = False

    def __post_init__(self) -> None:
        if self.tool_class not in TOOL_CLASSES:
            raise ValueError(
                f"unknown tool_class {self.tool_class!r}; known: {sorted(TOOL_CLASSES)}"
            )
        if self.as_of and self.tool_class != "look":
            raise ValueError(
                f"as_of=True is valid only for 'look' tools, not {self.tool_class!r}"
            )
        if self.outlasts_talk and self.tool_class != "look":
            raise ValueError(
                f"outlasts_talk=True is valid only for 'look' tools, not {self.tool_class!r}"
            )
        if self.reported_to_subject and self.tool_class != "look":
            raise ValueError(
                f"reported_to_subject=True is valid only for 'look' tools, not {self.tool_class!r}"
            )

    @property
    def group(self) -> ToolGroup:
        return self.for_people.group if self.for_people else self.plumbing_of or "other"

    @property
    def does(self) -> Literal["looks", "changes"]:
        return "looks" if self.side_effect_state == "none" else "changes"

    @property
    def looks_up(self) -> bool:
        """Whether a use of it looks something up, which fetching a tool or a skill does not."""
        return self.does == "looks" and self.tool_class != "runtime"


SIDE_EFFECT_STATES: frozenset[str] = frozenset({"none", "confirmed", "unknown"})

IDEMPOTENCY_VALUES: frozenset[str] = frozenset({"idempotent", "non_idempotent"})

RETRY_POLICIES: frozenset[str] = frozenset({"safe", "unsafe_without_key", "never"})

TOOL_OCCASIONS: frozenset[str] = frozenset({"voice"})


def turn_occasion(*, voice: bool) -> str | None:
    """Derive the same occasion for tag and fire paths. None selects the text-turn resident set."""
    return "voice" if voice else None
