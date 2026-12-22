"""A person's choice to be off or on recognition, and the port that erases what was learned."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol

ChoiceState = Literal["off", "on"]
ShownState = Literal["off", "on", "not_started"]


@dataclass(frozen=True)
class RecognitionChoice:
    """One stored choice: under which id, off or on, who set it and when."""

    person_id: str
    state: ChoiceState
    set_by: str
    set_at: datetime


class LearnedErasure(Protocol):
    """Erases what one owner learned of a person, inside the caller's transaction."""

    async def erase(self, conn: Any, person_ids: tuple[str, ...], *, unit: str | None) -> None:
        """Erase what was learned of `person_ids` in `unit`, or in every unit when None. Raises
        on failure, so the caller's transaction undoes everything with it."""
        ...


def shown_state(
    choices: Sequence[RecognitionChoice], told: dict[str, datetime],
) -> tuple[ShownState, datetime | None]:
    """What the holder is shown: any id that is off keeps them off; on needs a notice in at
    least one unit, since the earliest notice or the later time they turned it on again."""
    offs = [c.set_at for c in choices if c.state == "off"]
    if offs:
        return "off", min(offs)
    if not told:
        return "not_started", None
    since = min(told.values())
    ons = [c.set_at for c in choices if c.state == "on"]
    return "on", max([since, *ons])


class RecognitionChoices(Protocol):
    """People's store of the choice, over a whole identity family, canonical id first."""

    async def choices(self, person_ids: Sequence[str]) -> tuple[RecognitionChoice, ...]: ...

    async def turn_off(
        self, person_ids: Sequence[str], *, set_by: str, erasers: Sequence[LearnedErasure],
    ) -> None: ...

    async def turn_on(self, person_ids: Sequence[str], *, set_by: str) -> None: ...
