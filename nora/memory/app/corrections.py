"""Use case for `intake` `correction`: the operator retires a lesson or learned skill."""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from nora.domain.api import OperationOutcome
from nora.memory.app.admission import AdmissionService
from nora.memory.domain.admission import Refusal
from nora.memory.domain.admission_ports import Stored, Unavailable
from nora.memory.domain.admission_proposals import Retire, Scope
from nora.memory.domain.lessons import (
    CorrectionRefusal,
    HeldLesson,
    Lessons,
    Retirement,
    lesson_revision,
    retirement_id,
)
from nora.memory.domain.operator_changes import operator_pass

log = logging.getLogger("nora.memory.corrections")


async def retire_lesson(
    admission: AdmissionService, lesson: HeldLesson, *, operation: UUID,
) -> Stored | Refusal | Unavailable:
    """End `lesson` as the operator; it is not learned again from what taught it."""
    [outcome] = (await admission.admit((Retire(
        id=retirement_id(operation), base=lesson.id, basis="inferred",
        scope=Scope(lesson.unit, exposure=None), reasoning="deduced", confidence="high",
        expected_kind="claim",
    ),), operator_pass(lesson.unit, operation), (lesson.id,))).outcomes
    return outcome


@dataclass(frozen=True, slots=True)
class Correction:
    """How one ended. `revision` is the one now, where another was named."""

    outcome: OperationOutcome
    reason: CorrectionRefusal | None = None
    revision: str | None = None
    recorded_at: datetime | None = None


class LessonCorrections:
    """What was retired is its own record; one that was refused left none and is judged anew."""

    def __init__(
        self, *, lessons: Lessons, admission: AdmissionService,
        units: Callable[[], Collection[str]],
    ) -> None:
        self._lessons, self._admission, self._units = lessons, admission, units

    async def correct(
        self, operation: UUID, *, unit: str, subject: str, revision: str,
    ) -> Correction:
        done = await self.recorded(operation)
        if done is not None:
            return _again(done, unit, subject)
        found = () if unit not in self._units() else await self._lessons.lessons(
            (unit,), state="live", id_=subject)
        if not found:
            return Correction(OperationOutcome.REJECTED, "no_such_lesson")
        [lesson] = found
        if (now := lesson_revision(lesson)) != revision:
            return Correction(OperationOutcome.REJECTED, "stale_revision", now)
        outcome = await retire_lesson(self._admission, lesson, operation=operation)
        # Read back also where it was refused: the same operation may have come first.
        try:
            done = await self.recorded(operation)
        except Exception as exc:  # noqa: BLE001 — whether it was written is not known now
            log.error("a correction could not be read back: %s", type(exc).__name__)
            return Correction(OperationOutcome.UNCERTAIN)
        if done is not None:
            return _again(done, unit, subject)
        if isinstance(outcome, Refusal):
            if outcome.reason == "stale_base":  # it was revised or retired in between
                return Correction(OperationOutcome.REJECTED, "no_such_lesson")
            log.error("a correction was refused: %s", outcome.reason)
        return Correction(OperationOutcome.UNAVAILABLE)

    async def recorded(self, operation: UUID) -> Retirement | None:
        return await self._lessons.retirement(operation)


def _again(done: Retirement, unit: str, subject: str) -> Correction:
    if (done.unit, done.subject) != (unit, subject):
        return Correction(OperationOutcome.REJECTED, "operation_conflict")
    return Correction(OperationOutcome.COMPLETE, recorded_at=done.recorded_at)
