"""The `management` operations that change groups, servers and rooms, and the sign from inside that
a room or a server added from outside waits for (`docs/design/identity/resources.md`).

What is asked is decided and stored under the lock every change of access takes, on the rows as they
stand, and is `complete` once the grant store has the tree that came out."""

from __future__ import annotations

import logging
from dataclasses import replace
from types import MappingProxyType
from uuid import UUID

from nora.domain.api import Caller, CallerKind, OperationAnswer, OperationOutcome, Read, ReadOutcome
from nora.domain.managed import (
    OperationJournalState,
    OperationRecord,
    OutcomeStatus,
)
from nora.domain.registry_rows import (
    RegistryRefusedError,
    RegistryTransaction,
)
from nora.people.app.authentication import list_own_sessions
from nora.people.app.managed import ManagedServices
from nora.people.app.management_reach import resource_id
from nora.people.app.registry_edits import decide
from nora.people.app.registry_stage import (
    ChangeRefusedError,
    Effects,
    RegistryAsked,
    revision_of,
)
from nora.people.app.registry_steps import agreed
from nora.people.app.session_operations import (
    REASONS,
    ManagementOperation,
    ManagementRejection,
    answer,
    journal_id,
    operation_read,
)
from nora.people.domain.sessions import SessionAuthority

log = logging.getLogger("nora.people.registry_operations")

#: What these operations are called in the journal: the kind a request has.
REGISTRY_KINDS = frozenset({
    "add_unit", "add_room", "add_space", "change_resource", "move_resource", "remove_resource",
    "restore_resource"})
_STORED = frozenset({OperationOutcome.COMPLETE, OperationOutcome.INCOMPLETE})


def _unavailable(asked: RegistryAsked) -> ManagementOperation:
    return _ended(asked, OperationOutcome.UNAVAILABLE)


def _ended(
    asked: RegistryAsked, outcome: OperationOutcome, reason: ManagementRejection | None = None,
    *, revision: str | None = None, effects: Effects | None = None,
) -> ManagementOperation:
    return ManagementOperation(UUID(asked.id), asked.kind, asked.subject, outcome, reason,
                               revision=revision, effects=effects)


def _from_record(record: OperationRecord, operation_id: UUID) -> ManagementOperation:
    """The record as its actor reads it: one that is not in force yet is finished by Nora."""
    closed = record.state is OperationJournalState.COMPLETE
    return ManagementOperation(
        operation_id, record.kind, record.snapshot.get("resource"),
        OperationOutcome(record.outcome) if closed else OperationOutcome.INCOMPLETE,
        REASONS.get(record.detail), recorded_at=record.recorded_at)


class RegistryOperations:
    """Changes the registry for whoever may, and reads their record of it back. Without a record the
    host's file holds the rooms: everything is refused with that word and nothing is written."""

    def __init__(self, *, services: ManagedServices, sessions: SessionAuthority) -> None:
        self._changes, self._sessions = services.registry_changes, sessions
        self._record, self._clock = self._changes.record, self._changes.clock
        self._bindings = services.bindings

    # --- what a signed-in person asks for ---------------------------------

    async def refused_first(
        self, caller: Caller, asked: RegistryAsked,
    ) -> OperationAnswer[ManagementOperation] | None:
        """What no fresh proof would help: the host's file holds the rooms, or the caller has no
        passkey and no second factor. Nothing is recorded."""
        if self._record is None:
            done = _ended(asked, OperationOutcome.REJECTED, "at_host")
        elif caller.person_id is not None and await self._strong(caller.person_id) is False:
            done = _ended(asked, OperationOutcome.DENIED, "no_second_factor")
        else:
            return None
        return answer(done.outcome, done, self._clock())

    async def submit(
        self, caller: Caller, asked: RegistryAsked,
    ) -> OperationAnswer[ManagementOperation]:
        """Carry `asked` out as the caller, or answer what became of it when sent before."""
        observed_at = self._clock()
        if caller.kind is not CallerKind.PERSON or caller.person_id is None:
            return answer(OperationOutcome.UNAVAILABLE, None, observed_at)
        refused = await self.refused_first(caller, asked)
        if refused is not None or self._record is None:
            return refused or answer(OperationOutcome.UNAVAILABLE, None, observed_at)
        key = journal_id(caller.person_id, UUID(asked.id))
        try:
            listed, _ = await list_own_sessions(
                caller, bindings=self._bindings, sessions=self._sessions)
            signed_in = (listed.status is OutcomeStatus.COMPLETE
                         and await self._strong(caller.person_id) is True)
            async with self._record.changing() as held:
                before = await self._bindings.operation(key)
                if before is not None:
                    done = self._replayed(before, asked)
                elif not signed_in:
                    done = _unavailable(asked)
                else:
                    done = await self._carry_out(held, caller.person_id, asked, key)
            if before is None and done.outcome in _STORED:
                done = await self._followed(done, key)
        except RegistryRefusedError as exc:
            log.error("a change of the registry was refused by its rules: %s", exc)
            # What a statement names may be a channel that this process cannot list just now.
            done = (_ended(asked, OperationOutcome.REJECTED, "not_possible")
                    if await self._changes.topology.rooms_known() else _unavailable(asked))
        except Exception as exc:  # noqa: BLE001 — the journal says whether anything was begun
            log.error("registry change not finished: error=%s", type(exc).__name__)
            done = await self._after_failure(asked, key)
        return answer(done.outcome, done, observed_at)

    async def get(self, caller: Caller, *, operation_id: str) -> Read[ManagementOperation]:
        """Read back one of the caller's own changes of the registry."""
        observed_at = self._clock()
        if caller.kind is not CallerKind.PERSON or caller.person_id is None:
            return operation_read(ReadOutcome.UNAVAILABLE, None, observed_at)
        try:
            parsed = UUID(operation_id)
        except ValueError:
            return operation_read(ReadOutcome.NOTHING_FOUND, None, observed_at)
        try:
            record = await self._bindings.operation(journal_id(caller.person_id, parsed))
        except Exception as exc:  # noqa: BLE001 — fail closed as unavailable
            log.error("registry change record not read: error=%s", type(exc).__name__)
            return operation_read(ReadOutcome.UNAVAILABLE, None, observed_at)
        if record is None or record.kind not in REGISTRY_KINDS:
            return operation_read(ReadOutcome.NOTHING_FOUND, None, observed_at)
        return operation_read(ReadOutcome.OK, _from_record(record, parsed), observed_at)

    async def _strong(self, person: str) -> bool | None:
        """Whether `person` has a passkey or a second factor; None when that is unknown."""
        outcome, strong = await self._sessions.strong_proofs(external_id=person)
        if outcome.status is OutcomeStatus.DENIED:
            return False
        return None if strong is None else bool(strong.kinds)

    def _replayed(self, record: OperationRecord, asked: RegistryAsked) -> ManagementOperation:
        same = record.kind == asked.kind and record.snapshot.get("asked") == asked.snapshot()
        return (_from_record(record, UUID(asked.id)) if same
                else _ended(asked, OperationOutcome.REJECTED, "operation_conflict"))

    async def _after_failure(self, asked: RegistryAsked, key: str) -> ManagementOperation:
        try:
            record = await self._bindings.operation(key)
        except Exception:  # noqa: BLE001 — whether it was begun is unknown
            return _ended(asked, OperationOutcome.UNCERTAIN)
        return _unavailable(asked) if record is None else self._replayed(record, asked)

    async def _carry_out(
        self, held: RegistryTransaction, person: str, asked: RegistryAsked, key: str,
    ) -> ManagementOperation:
        """Decide and store under the lock that `held` keeps. Incomplete: it is not in force yet."""
        read = await self._changes.stage(held, person)
        if read is None:
            return _unavailable(asked)
        stage, _ = read
        try:
            done = decide(stage, asked)
            effects = agreed(await self._changes.told(held, stage, done), asked.snapshot() | {
                "id": asked.id}, asked.confirmed)
        except ChangeRefusedError as refused:
            return await self._refuse(person, asked, key, refused)
        outcome = await self._changes.store(
            held, stage, done, asked.kind, key, person, {"asked": asked.snapshot()})
        return ManagementOperation(
            UUID(asked.id), asked.kind, resource_id(done.place), outcome, effects=effects,
            revision=revision_of(done.rows, done.place))

    async def _followed(self, done: ManagementOperation, key: str) -> ManagementOperation:
        """What was stored, in force and as its record has it; it is stored whatever comes now."""
        if done.outcome is OperationOutcome.COMPLETE:
            await self._changes.topology.refresh()  # it changed no tree, but how a room is set
            record = await self._bindings.operation(key)
        else:
            record = await self._changes.in_force(key)
        if record is None:
            return done
        return replace(done, outcome=_from_record(record, done.id).outcome,
                       recorded_at=record.recorded_at)

    async def _refuse(
        self, person: str, asked: RegistryAsked, key: str, refused: ChangeRefusedError,
    ) -> ManagementOperation:
        """End it with nothing applied. The id is spent, but not by a question that is open yet."""
        outcome = OperationOutcome.DENIED if refused.denied else OperationOutcome.REJECTED
        done = _ended(asked, outcome, refused.reason, revision=refused.revision,
                      effects=refused.effects)
        if refused.reason == "unconfirmed":
            return done
        written = await self._bindings.record_operation(OperationRecord(
            key, asked.kind, OperationJournalState.COMPLETE, MappingProxyType({}),
            outcome=outcome.value, detail=refused.reason, actor=person,
            snapshot=MappingProxyType({"asked": asked.snapshot(), "resource": asked.subject})))
        record = await self._bindings.operation(key)
        if written.status is not OutcomeStatus.COMPLETE or record is None:
            return _unavailable(asked)
        return replace(done, recorded_at=record.recorded_at)

