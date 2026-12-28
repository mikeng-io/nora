"""The writing side of the graph: who writes, what one write is, and how it is answered.

Its adapter is the one way in for what Nora proposes. What a source brings or code computes needs
no answer: its writer calls the store part below in its own transaction."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from typing import Literal, Protocol

from nora.memory.domain.admission import Admitted, Refusal
from nora.memory.domain.admission_ports import Stored, Unavailable
from nora.memory.domain.admission_proposals import (
    AddEdge,
    AnswerDeed,
    CloseIntention,
    MergeEntities,
    Occasion,
    PassContext,
    Retire,
    Revise,
)

WriteAuthority = Literal["reflection", "conversation", "judge", "recognition", "operator"]
WriteAction = Literal["add", "join", "revise", "end"]

#: One write, which is stored whole or not at all: a decided proposal with the things it is about
#: and its further deliveries, an intention that is closed, or the answer to a deed.
GraphWrite = Admitted | CloseIntention | AnswerDeed
#: Written, refused with the reason, or unavailable with whether it may be written all the same.
WriteResult = Stored | Refusal | Unavailable

_AUTHORITY: dict[Occasion, WriteAuthority] = {
    "called": "conversation", "proactive": "conversation", "live": "conversation",
    "wake": "reflection", "review": "judge", "recognition": "recognition", "operator": "operator",
}
_MAY: dict[WriteAuthority, tuple[WriteAction, ...]] = {
    "reflection": ("add", "join", "revise", "end"),
    "conversation": ("add", "join", "revise", "end"),
    "judge": ("add",),
    "recognition": ("add", "end"),
    "operator": ("join", "revise", "end"),
}


@dataclass(frozen=True, slots=True)
class WriteContext:
    """Who writes, on whose authority, in which unit and place, and what they were shown. Code
    mints it from the pass; no writer chooses or widens it."""

    authority: WriteAuthority
    by: PassContext
    shown: frozenset[str]

    @classmethod
    def of_pass(cls, by: PassContext, shown: Collection[str]) -> WriteContext:
        return cls(_AUTHORITY[by.occasion], by, frozenset(shown))


def action_of(write: GraphWrite) -> WriteAction:
    said = write.proposal if isinstance(write, Admitted) else write
    if isinstance(said, (Retire, CloseIntention)):
        return "end"
    if isinstance(said, Revise):
        return "revise"
    return "join" if isinstance(said, (AddEdge, MergeEntities)) else "add"


def rows_named(write: GraphWrite) -> frozenset[str]:
    """Every row a write names that is not of its own making."""
    if isinstance(write, CloseIntention):
        return frozenset({write.id, write.witness})
    if isinstance(write, AnswerDeed):
        return frozenset({write.deed_id, *write.written})
    parts = (write, *write.topics, *write.deliveries)
    named = {end for part in parts for link in part.links for end in (link.source, link.target)}
    named.update(part.base.id for part in parts if part.base is not None)
    return frozenset(named - {part.row.id for part in parts})


def refused(context: WriteContext, write: GraphWrite) -> Refusal | None:
    """Why this writer may not make this write, whatever the graph holds."""
    if action_of(write) not in _MAY[context.authority]:
        return Refusal("occasion_basis", "basis")
    if not rows_named(write) <= context.shown:
        return Refusal("citation_not_shown", "citations")
    return None


class GraphWriteEngine(Protocol):
    async def write(self, context: WriteContext, write: GraphWrite) -> WriteResult:
        """Make one write in a transaction of its own."""
        ...
