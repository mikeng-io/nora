"""What a person answered to being recognised, and the port that erases what was learned."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol

ChoiceState = Literal["off", "on"]
ShownState = Literal["off", "on", "included", "unanswered", "not_started"]
#: Which of some people, each given by all their ids, count as yes in a unit, or anywhere when
#: None, for as long as they have not said no. It raises when that cannot be read.
Included = Callable[
    [Collection[tuple[str, ...]], str | None], Awaitable[Collection[tuple[str, ...]]]]
#: Who set a choice that was made at the host for the person who asked.
OPERATOR = "operator"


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


def _answers(
    choices: Collection[RecognitionChoice], person_ids: Collection[str],
) -> list[RecognitionChoice]:
    """What counts of a person's stored choices: any no, else a yes of theirs or the operator."""
    mine = [c for c in choices if c.person_id in person_ids]
    return [c for c in mine if c.state == "off"] or [
        c for c in mine if c.set_by in person_ids or c.set_by == OPERATOR]


def answered(
    choices: Collection[RecognitionChoice], person_ids: Collection[str],
) -> ChoiceState | None:
    """What a person said to being recognised, whose ids are all of `person_ids`. None: they have
    not answered, which lets Nora do no more than a no unless they are included."""
    return next((c.state for c in _answers(choices, person_ids)), None)


def shown_state(
    choices: Collection[RecognitionChoice], person_ids: Collection[str], *, running: bool,
    included: bool = False,
) -> tuple[ShownState, datetime | None]:
    """What the holder is shown: their no, since the first; else whether this deployment recognises
    anyone at all; else their yes, since the last, or how it stands while they have not answered."""
    said, since = answered(choices, person_ids), [
        c.set_at for c in _answers(choices, person_ids)]
    if said == "off":
        return said, min(since)
    if not running:
        return "not_started", None
    if said:
        return said, max(since)
    return "included" if included else "unanswered", None


class RecognitionChoices(Protocol):
    """People's store of the choice, over a whole identity family, canonical id first."""

    async def choices(self, person_ids: Sequence[str]) -> tuple[RecognitionChoice, ...]: ...

    async def turn_off(
        self, person_ids: Sequence[str], *, set_by: str, erasers: Sequence[LearnedErasure],
    ) -> None: ...

    async def turn_on(self, person_ids: Sequence[str], *, set_by: str) -> None: ...
