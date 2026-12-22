"""The `management` operations «turn recognition off» and «turn it on», and the holder's own
recognition state.

The subject is always the caller. Off is recorded and everything learned of the person erased
in one transaction; the journal is written apart from it, so an off sent again after a crash
between them applies again, erases nothing more and completes. An on left pending is never
applied again: it answers uncertain."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from types import MappingProxyType
from uuid import UUID

from nora.domain.api import Caller, CallerKind, OperationAnswer, OperationOutcome
from nora.domain.managed import (
    OperationConflictError,
    OperationJournalState,
    OperationRecord,
    OutcomeStatus,
)
from nora.domain.managed_ports import BindingStore
from nora.domain.recognition import RecognitionNotice
from nora.people.app.session_operations import (
    ManagementOperation,
    answer,
    final_record,
    from_record,
    journal_id,
)
from nora.people.domain.recognition import (
    LearnedErasure,
    RecognitionChoices,
    ShownState,
    shown_state,
)

log = logging.getLogger("nora.people.recognition")

TURN_OFF_RECOGNITION = "turn_off_recognition"
TURN_ON_RECOGNITION = "turn_on_recognition"
RECOGNITION_KINDS = frozenset({TURN_OFF_RECOGNITION, TURN_ON_RECOGNITION})
_STEP = "choice"


@dataclass(frozen=True)
class OwnRecognition:
    """What the holder is shown of their own recognition."""

    state: ShownState
    since: datetime | None


def _now_utc() -> datetime:
    return datetime.now(UTC)


class RecognitionOperations:
    """Turn the caller's recognition off or on, and read their own state."""

    def __init__(
        self,
        *,
        bindings: BindingStore,
        choices: RecognitionChoices,
        erasers: Sequence[LearnedErasure],
        notice: RecognitionNotice,
        clock: Callable[[], datetime] = _now_utc,
    ) -> None:
        self._bindings = bindings
        self._choices = choices
        self._erasers = tuple(erasers)
        self._notice = notice
        self._clock = clock

    async def own(self, person_id: str) -> OwnRecognition | None:
        """The holder's own state; None when the choice or the notice cannot be read."""
        try:
            ids = await self._bindings.identity_ids(person_id)
            if ids is None:
                return None
            choices = await self._choices.choices(ids)
            told = dict(await self._notice.told(ids))
        except Exception as exc:  # noqa: BLE001 — unknown, never a guess
            log.error("recognition state unavailable: error=%s", type(exc).__name__)
            return None
        state, since = shown_state(choices, told)
        return OwnRecognition(state, since)

    async def submit(
        self, caller: Caller, *, kind: str, operation_id: UUID,
    ) -> OperationAnswer[ManagementOperation]:
        """Apply `kind` to the caller; `complete` only once the choice reads back as set."""
        observed_at = self._clock()
        if (caller.kind is not CallerKind.PERSON or caller.person_id is None
                or kind not in RECOGNITION_KINDS):
            return answer(OperationOutcome.UNAVAILABLE, None, observed_at)
        actor = caller.person_id
        pending = OperationRecord(
            journal_id(actor, operation_id), kind, OperationJournalState.PENDING,
            MappingProxyType({_STEP: "pending"}),
            snapshot=MappingProxyType({"actor": actor, "id": str(operation_id)}),
        )
        refused = ManagementOperation(
            operation_id, kind, None, OperationOutcome.REJECTED, "operation_conflict")
        # Off erases what every owner learned; with no eraser wired it would only say so.
        if kind == TURN_OFF_RECOGNITION and not self._erasers:
            return answer(OperationOutcome.UNAVAILABLE, None, observed_at)
        try:
            recorded = await self._bindings.operation(pending.operation_id)
            if recorded is not None:
                if recorded.kind != kind or dict(recorded.snapshot) != dict(pending.snapshot):
                    return answer(OperationOutcome.REJECTED, refused, observed_at)
                if (recorded.state is OperationJournalState.COMPLETE
                        or kind == TURN_ON_RECOGNITION):
                    found = from_record(recorded)
                    return answer(found.outcome, found, observed_at)
            ids = await self._bindings.identity_ids(actor)
            if ids is None:
                return answer(OperationOutcome.UNAVAILABLE, None, observed_at)
            if recorded is None:
                written = await self._bindings.record_operation(pending)
                if written.status is not OutcomeStatus.COMPLETE:
                    return answer(OperationOutcome.UNAVAILABLE, None, observed_at)
        except OperationConflictError:
            return answer(OperationOutcome.REJECTED, refused, observed_at)
        except Exception as exc:  # noqa: BLE001 — nothing was changed
            log.error("recognition choice not attempted: error=%s", type(exc).__name__)
            return answer(OperationOutcome.UNAVAILABLE, None, observed_at)
        return await self._apply(pending, ids, actor, observed_at)

    async def _apply(
        self, pending: OperationRecord, ids: tuple[str, ...], actor: str, observed_at: datetime,
    ) -> OperationAnswer[ManagementOperation]:
        off = pending.kind == TURN_OFF_RECOGNITION
        try:
            if off:
                await self._choices.turn_off(ids, set_by=actor, erasers=self._erasers)
            else:
                await self._choices.turn_on(ids, set_by=actor)
            stored = await self._choices.choices(ids)
        except Exception as exc:  # noqa: BLE001 — the transaction is undone; off may be resent
            log.error("recognition choice not applied: error=%s", type(exc).__name__)
            outcome = OperationOutcome.UNAVAILABLE if off else OperationOutcome.UNCERTAIN
            return answer(outcome, None, observed_at)
        if any(c.state == "off" for c in stored) is not off:
            return answer(OperationOutcome.UNCERTAIN, None, observed_at)
        final = final_record(pending, OperationOutcome.COMPLETE, "", step=_STEP)
        try:
            written = await self._bindings.update_operation(final)
        except Exception as exc:  # noqa: BLE001 — the choice stands; the record cannot say so
            log.error("recognition record not finished: error=%s", type(exc).__name__)
            written = None
        if written is None or written.status is not OutcomeStatus.COMPLETE:
            return answer(OperationOutcome.UNCERTAIN, None, observed_at)
        return answer(OperationOutcome.COMPLETE, from_record(final), observed_at)
