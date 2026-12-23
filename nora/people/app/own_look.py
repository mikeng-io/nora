"""The `management` operation «profile»: a person chooses how they are drawn.

The subject is always the caller. The look and the operation's record are one write, so an
operation sent again answers what was recorded and never puts an older look back."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime
from types import MappingProxyType
from uuid import UUID

from nora.domain.api import Caller, CallerKind, OperationAnswer, OperationOutcome
from nora.domain.managed import OperationJournalState, OperationRecord
from nora.people.app.session_operations import (
    ManagementOperation,
    answer,
    final_record,
    from_record,
    journal_id,
)
from nora.people.domain.people_in_reach import Look, LookWrites

log = logging.getLogger("nora.people.own_look")

PROFILE = "profile"
_STEP = "look"


def _now_utc() -> datetime:
    return datetime.now(UTC)


class LookOperations:
    """Set the caller's whole look, once for each operation id."""

    def __init__(self, looks: LookWrites, *, clock: Callable[[], datetime] = _now_utc) -> None:
        self._looks = looks
        self._clock = clock

    async def submit(
        self, caller: Caller, *, operation_id: UUID, look: Look,
    ) -> OperationAnswer[ManagementOperation]:
        """Store `look` for the caller; the same id with another look is refused."""
        observed_at = self._clock()
        if caller.kind is not CallerKind.PERSON or caller.person_id is None:
            return answer(OperationOutcome.UNAVAILABLE, None, observed_at)
        actor = caller.person_id
        record = final_record(
            OperationRecord(
                journal_id(actor, operation_id), PROFILE, OperationJournalState.PENDING,
                MappingProxyType({_STEP: "pending"}),
                snapshot=MappingProxyType(
                    {"actor": actor, "id": str(operation_id), "look": asdict(look)}),
            ), OperationOutcome.COMPLETE, "", step=_STEP)
        try:
            stored = await self._looks.choose(actor, look, record)
        except Exception as exc:  # noqa: BLE001 — sending it again settles whether it was kept
            log.error("look not stored: error=%s", type(exc).__name__)
            return answer(OperationOutcome.UNAVAILABLE, None, observed_at)
        if stored.kind != PROFILE or dict(stored.snapshot) != dict(record.snapshot):
            return answer(OperationOutcome.REJECTED, ManagementOperation(
                operation_id, PROFILE, None, OperationOutcome.REJECTED, "operation_conflict",
            ), observed_at)
        found = from_record(stored)
        return answer(found.outcome, found, observed_at)
