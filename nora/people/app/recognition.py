"""The `management` operations «turn recognition off», «turn it on» and «I was told», and the
holder's own recognition state. The subject is always the caller. Off and the erasure are one
transaction; the journal is apart, so an off sent again after a crash applies again, erases nothing
more and completes. An on left pending is never applied again: it answers uncertain."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Collection, Sequence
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
from nora.people.app.session_operations import (
    ManagementOperation,
    answer,
    final_record,
    from_record,
    journal_id,
)
from nora.people.domain.recognition import (
    Included,
    LearnedErasure,
    RecognitionChoices,
    ShownState,
    answered,
    shown_state,
)

log = logging.getLogger("nora.people.recognition")

TURN_OFF_RECOGNITION = "turn_off_recognition"
TURN_ON_RECOGNITION = "turn_on_recognition"
ACKNOWLEDGE_RECOGNITION = "acknowledge_recognition"
RECOGNITION_KINDS = frozenset({
    TURN_OFF_RECOGNITION, TURN_ON_RECOGNITION, ACKNOWLEDGE_RECOGNITION})
_STEP = "choice"
#: How many links in a row may add an id to a person while they are being turned off.
_LINKS_FOLLOWED = 3

IdentityIds = Callable[[str], Awaitable[tuple[str, ...] | None]]


@dataclass(frozen=True)
class OwnRecognition:
    """What the holder is shown of their own recognition. `told`: they closed the notice of what
    they did not answer to, or never needed one. `everywhere`: False while they are included in some
    of their units alone. `group_pictures`: rooms' pictures name them too."""

    state: ShownState
    since: datetime | None
    told: bool = True
    everywhere: bool = True
    group_pictures: bool = False


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _told(person_id: str, *, group_pictures: bool) -> OperationRecord:
    """The one record that a person was told, on any device; rooms' pictures are told of anew."""
    what = "recognition-told-rooms" if group_pictures else "recognition-told"
    return OperationRecord(
        f"{what}:{person_id}", ACKNOWLEDGE_RECOGNITION, OperationJournalState.COMPLETE,
        MappingProxyType({}), snapshot=MappingProxyType({"actor": person_id}),
        outcome=OperationOutcome.COMPLETE.value)


async def _turn_off(
    person_id: str, *, identity_ids: IdentityIds, choices: RecognitionChoices,
    erasers: Sequence[LearnedErasure],
) -> tuple[str, ...]:
    # A link committed while the lock was awaited saw no off, so the ids it added go off too.
    ids = await identity_ids(person_id)
    for _ in range(_LINKS_FOLLOWED):
        if not ids:
            break
        await choices.turn_off(ids, set_by=person_id, erasers=erasers)
        now = await identity_ids(person_id)
        if now == ids:
            return ids
        ids = now
    raise RuntimeError("the person's ids cannot be read")


class RecognitionOff:
    """Turn a person's recognition off where they asked in chat. Sending it twice changes nothing,
    so it needs no journal."""

    def __init__(
        self, *, choices: RecognitionChoices, erasers: Sequence[LearnedErasure],
        identity_ids: IdentityIds,
    ) -> None:
        self._choices = choices
        self._erasers = tuple(erasers)
        self._identity_ids = identity_ids

    async def __call__(self, person_id: str) -> None:
        """Turn `person_id` off under every id and erase what was learned; raise unless the
        choice then reads back as off."""
        if not self._erasers:
            raise RuntimeError("nothing is wired to erase what was learned")
        ids = await _turn_off(person_id, identity_ids=self._identity_ids, choices=self._choices,
                              erasers=self._erasers)
        if answered(await self._choices.choices(ids), ids) != "off":
            raise RuntimeError("the choice did not read back as off")


class RecognitionOperations:
    """Turn the caller's recognition off or on, record that they were told of it, and read their
    own state. Without `included` nobody is recognised before they said yes."""

    def __init__(
        self,
        *,
        bindings: BindingStore,
        choices: RecognitionChoices,
        erasers: Sequence[LearnedErasure],
        running: bool,
        included: Included | None = None,
        units_of: Callable[[str], Awaitable[Collection[str]]] | None = None,
        group_pictures: bool = False,
        clock: Callable[[], datetime] = _now_utc,
    ) -> None:
        self._group_pictures = group_pictures
        self._included = included
        self._units_of = units_of
        self._bindings = bindings
        self._choices = choices
        self._erasers = tuple(erasers)
        self._running = running
        self._clock = clock

    async def own(self, person_id: str) -> OwnRecognition | None:
        """The holder's own state; None when the choice cannot be read."""
        try:
            ids = await self._bindings.identity_ids(person_id)
            if ids is None:
                return None
            choices = await self._choices.choices(ids)
            included = (self._running and self._included is not None
                        and answered(choices, ids) is None
                        and bool(await self._included((ids,), None)))
            state, since = shown_state(choices, ids, running=self._running, included=included)
            # Whoever said yes was asked of posts alone, unless the question named rooms as well.
            told = state not in ("included", *(("on",) if self._group_pictures else ())) or any(
                [await self._bindings.operation(_told(
                    i, group_pictures=self._group_pictures).operation_id) for i in ids])
            everywhere = not included or await self._included_everywhere(ids)
        except Exception as exc:  # noqa: BLE001 — unknown, never a guess
            log.error("recognition state unavailable: error=%s", type(exc).__name__)
            return None
        return OwnRecognition(
            state, since, told, everywhere, self._running and self._group_pictures)

    async def _included_everywhere(self, ids: tuple[str, ...]) -> bool:
        if self._included is None or self._units_of is None:
            return True
        return all([await self._included((ids,), unit) for unit in await self._units_of(ids[0])])

    async def submit(
        self, caller: Caller, *, kind: str, operation_id: UUID,
    ) -> OperationAnswer[ManagementOperation]:
        """Apply `kind` to the caller; `complete` only once the choice reads back as set."""
        observed_at = self._clock()
        if (caller.kind is not CallerKind.PERSON or caller.person_id is None
                or kind not in RECOGNITION_KINDS
                # Only the person can say that they were told, never a client acting for them.
                or (kind == ACKNOWLEDGE_RECOGNITION and caller.session_id is None)):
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
                recorded = await self._bindings.operation(pending.operation_id)
        except OperationConflictError:
            return answer(OperationOutcome.REJECTED, refused, observed_at)
        except Exception as exc:  # noqa: BLE001 — nothing was changed
            log.error("recognition choice not attempted: error=%s", type(exc).__name__)
            return answer(OperationOutcome.UNAVAILABLE, None, observed_at)
        return await self._apply(recorded or pending, ids, actor, observed_at)

    async def _note_told(self, person_id: str) -> None:
        await self._bindings.record_operation(
            _told(person_id, group_pictures=self._group_pictures))

    async def _apply(
        self, pending: OperationRecord, ids: tuple[str, ...], actor: str, observed_at: datetime,
    ) -> OperationAnswer[ManagementOperation]:
        off, told = (pending.kind == kind for kind in (
            TURN_OFF_RECOGNITION, ACKNOWLEDGE_RECOGNITION))
        try:
            if told:
                await self._note_told(ids[0])
            elif off:
                ids = await _turn_off(actor, identity_ids=self._bindings.identity_ids,
                                      choices=self._choices, erasers=self._erasers)
            else:
                await self._choices.turn_on(ids, set_by=actor)
                await self._note_told(ids[0])
            stored = await self._choices.choices(ids)
        except Exception as exc:  # noqa: BLE001 — may be partly applied; off may be resent
            log.error("recognition choice not applied: error=%s", type(exc).__name__)
            outcome = OperationOutcome.UNAVAILABLE if off else OperationOutcome.UNCERTAIN
            return answer(outcome, None, observed_at)
        if not told and answered(stored, ids) != ("off" if off else "on"):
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
