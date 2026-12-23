"""One journaled `management` change of the caller's own, whatever it changes.

It runs under that person's lock: Kratos writes an identity whole, so two changes of one person
at once could undo each other, and a rule that counts what is left counts what stays. The lock
that code sign-in shares is not held: this asks Kratos many times.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from types import MappingProxyType
from uuid import UUID

from nora.domain.api import Caller, CallerKind, OperationAnswer, OperationOutcome
from nora.domain.managed import OperationJournalState, OperationRecord, OutcomeStatus
from nora.domain.managed_ports import BindingStore
from nora.people.app.session_operations import (
    ManagementOperation,
    ManagementRejection,
    answer,
    final_record,
    from_record,
    journal_id,
)

log = logging.getLogger("nora.people.own_operations")

_STEP = "applied"
#: What a change came to, and why when it was refused. `unavailable` applied nothing.
Applied = tuple[OperationOutcome, ManagementRejection | None]


async def submit_own(
    caller: Caller, *, kind: str, operation_id: UUID, subject: str | None,
    apply: Callable[[str], Awaitable[Applied]], bindings: BindingStore, observed_at: datetime,
    repeatable: bool = False,
) -> OperationAnswer[ManagementOperation]:
    """Record the change, apply it to the caller's own person and record how it ended. Sent
    again, one that ended answers from its record; one left open is `uncertain`, or applied
    again when `repeatable`, because doing it twice changes nothing."""
    if caller.kind is not CallerKind.PERSON or caller.person_id is None:
        return answer(OperationOutcome.UNAVAILABLE, None, observed_at)
    actor = caller.person_id
    pending = OperationRecord(
        journal_id(actor, operation_id), kind, OperationJournalState.PENDING,
        MappingProxyType({_STEP: "pending"}),
        snapshot=MappingProxyType({
            "actor": actor, "id": str(operation_id),
            **({} if subject is None else {"subject": subject})}),
    )
    attempted = False
    try:
        async with bindings.person_lock(actor):
            recorded = await bindings.operation(pending.operation_id)
            if recorded is not None:
                if recorded.kind != kind or dict(recorded.snapshot) != dict(pending.snapshot):
                    refused = ManagementOperation(
                        operation_id, kind, subject, OperationOutcome.REJECTED,
                        "operation_conflict")
                    return answer(OperationOutcome.REJECTED, refused, observed_at)
                if recorded.state is OperationJournalState.COMPLETE or not repeatable:
                    found = from_record(recorded)
                    return answer(found.outcome, found, observed_at)
            elif (await bindings.record_operation(pending)).status is not OutcomeStatus.COMPLETE:
                return answer(OperationOutcome.UNAVAILABLE, None, observed_at)
            attempted = True
            outcome, reason = await apply(actor)
            if outcome is OperationOutcome.UNCERTAIN or (
                    repeatable and outcome is OperationOutcome.UNAVAILABLE):
                return answer(outcome, None, observed_at)
            final = final_record(pending, outcome, reason or "", step=_STEP)
            if (await bindings.update_operation(final)).status is not OutcomeStatus.COMPLETE:
                return answer(OperationOutcome.UNCERTAIN, None, observed_at)
            return answer(outcome, from_record(final), observed_at)
    except Exception as exc:  # noqa: BLE001 — never the payload, which may hold a proof
        log.error("own change not finished: kind=%s error=%s", kind, type(exc).__name__)
        outcome = OperationOutcome.UNCERTAIN if attempted else OperationOutcome.UNAVAILABLE
        return answer(outcome, None, observed_at)
