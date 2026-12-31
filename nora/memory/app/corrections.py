"""Use case for `intake` `correction`: the operator retires a lesson or learned skill."""

from __future__ import annotations

from collections.abc import Callable, Collection
from datetime import datetime
from uuid import UUID

from nora.domain.managed import OPERATOR_ACTOR
from nora.domain.values import now_utc
from nora.memory.app.intake import Answer, RecordedOperations
from nora.memory.app.subject_claims import DEFAULT_READ_TIMEOUT_SECONDS
from nora.memory.domain.operations import LessonRetiring, MemoryOperationIn, OperationRecords


class LessonCorrections(RecordedOperations):
    """Retire a lesson once per id. `units` are those that are on; no other holds one."""

    def __init__(
        self, *, store: OperationRecords, retiring: LessonRetiring,
        units: Callable[[], Collection[str]], clock: Callable[[], datetime] = now_utc,
        read_timeout: float = DEFAULT_READ_TIMEOUT_SECONDS,
    ) -> None:
        super().__init__(store=store, clock=clock, read_timeout=read_timeout)
        self._retiring, self._units = retiring, units

    async def correct(
        self, operation: UUID, *, unit: str, subject: str, revision: str,
    ) -> Answer:
        """End `subject` as it was read at `revision`; it is not learned again from what taught
        it. A repeat answers the first record, a refused one too."""

        async def _effect(op: MemoryOperationIn, observed_at: datetime) -> Answer:
            if unit not in self._units():
                return await self._reject(op, "no_such_lesson", observed_at)
            return self._from_write(
                await self._retiring.retire_lesson(op, seen=revision), op, observed_at)

        return await self._once(
            actor=OPERATOR_ACTOR, operation_id=operation, kind="correction", unit=unit,
            subject=subject, seen=revision, effect=_effect)
