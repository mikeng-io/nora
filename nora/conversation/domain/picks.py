"""A pick: a person's own choice of one option of an offer that was put to them."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

#: There is no such offer the actor may see, it was not put to them, it has closed, it has no such
#: option, or the operation's identity was used for another pick.
PickRejection = Literal[
    "no_such_offer", "not_asked", "offer_closed", "no_such_option", "operation_conflict"]


@dataclass(frozen=True)
class NewPick:
    """`offer` is the graph id of the offer's head; `asked_as` the ids it was put to that are the
    actor's."""

    unit: str
    offer: str
    actor: str
    asked_as: tuple[str, ...]
    option: str


@dataclass(frozen=True)
class RecordedPick:
    unit: str
    offer: str
    option: str
    recorded_at: datetime


class Picks(Protocol):
    async def find(self, actors: frozenset[str], operation_id: UUID) -> RecordedPick | None: ...

    async def record(
        self, pick: NewPick, *, operation_id: UUID, now: datetime,
    ) -> RecordedPick | PickRejection:
        """Record it as the actor's item and fold it into the offer, if it is still open and has
        that option; the same identity again answers with what it recorded."""
        ...
