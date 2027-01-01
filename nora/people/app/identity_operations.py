"""The `management` operations «register» and «suspend»: whoever manages members has an account seen
in a room registered as a new identity, and the operator at the host suspends one
(`docs/design/identity/access.md`). Both go through the one management boundary."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from types import MappingProxyType
from uuid import UUID, uuid4

from nora.domain.access_contract import Action, ResourceKind
from nora.domain.api import (
    Caller,
    CallerKind,
    OperationAnswer,
    OperationOutcome,
    Read,
    ReadOutcome,
)
from nora.domain.identity import Identifier
from nora.domain.managed import (
    OPERATOR_ACTOR,
    OperationConflictError,
    OperationJournalState,
    OperationRecord,
    Outcome,
    OutcomeStatus,
    PersonLifecycle,
)
from nora.domain.managed_ports import BindingStore
from nora.domain.management import (
    AccountRegistration,
    Actor,
    ActorKind,
    LifecycleAction,
    Operation,
    Scope,
    Target,
    TargetKind,
)
from nora.domain.values import now_utc
from nora.people.app.authentication import list_own_sessions
from nora.people.app.managed import ManagedServices
from nora.people.app.managed_ops import _ident_from, _scope_from
from nora.people.app.management_invocation import HumanManagement
from nora.people.app.management_reach import (
    ReachedResource,
    address_parts,
    id_named,
    read_reach,
    scope_of,
)
from nora.people.app.room_invocation import _typed_forms
from nora.people.app.session_operations import (
    REASONS,
    ManagementOperation,
    ManagementRejection,
    answer,
    journal_id,
    operation_read,
)
from nora.people.domain.member_lists import list_key
from nora.people.domain.sessions import SessionAuthority

log = logging.getLogger("nora.people.identity_operations")

REGISTER, SUSPEND = "register", "suspend"
#: What each is called in the journal, as the management boundary records it.
_REGISTERED, _SUSPENDED = "register_account", "suspend_identity"
#: What the boundary says of an account that somebody has, whenever it was taken.
_TAKEN = frozenset({"identifier-conflict", "stale-ownership-revision", "person-exists"})


@dataclass(frozen=True)
class RegisterAsked:
    """One request: `native_id` is any id the platform has of the account, `resource` the room it
    was seen in."""

    id: UUID
    platform: str
    native_id: str
    resource: str


@dataclass(frozen=True)
class SuspendAsked:
    id: UUID
    subject: str
    why: str


def _ended(
    asked: RegisterAsked, outcome: OperationOutcome, reason: ManagementRejection | None = None,
) -> ManagementOperation:
    return ManagementOperation(asked.id, REGISTER, None, outcome, reason)


def _of_registration(record: OperationRecord, operation_id: UUID) -> ManagementOperation:
    """The record as its actor reads it. What was begun names the new person too."""
    closed = record.state is OperationJournalState.COMPLETE
    outcome = OperationOutcome(record.outcome) if closed else OperationOutcome.INCOMPLETE
    reason = REASONS.get(record.detail) if closed else None
    return ManagementOperation(
        operation_id, REGISTER, record.snapshot.get("person_id"), outcome, reason,
        recorded_at=record.recorded_at)


class RegisterOperations:
    """Registers an account for a signed-in person who manages members where it was seen. Being
    registered allows nothing and joins nobody to an identity that is there already."""

    def __init__(
        self, *, services: ManagedServices, sessions: SessionAuthority,
        clock: Callable[[], datetime] = now_utc,
    ) -> None:
        self._bindings, self._topology = services.bindings, services.topology
        self._authority, self._access = services.authority, services.access
        self._lists = services.registry_changes.member_lists
        self._human = HumanManagement(
            services.bindings, services.registration, services.authority,
            services.scoped_profile)
        self._sessions, self._clock = sessions, clock

    async def refused_first(
        self, caller: Caller, asked: RegisterAsked,
    ) -> OperationAnswer[ManagementOperation] | None:
        """What no fresh proof would help: the host's file holds the people, or the caller has no
        passkey and no second factor. Nothing is recorded; what was sent before is answered as it
        ended."""
        if self._access.is_file_backend:
            done = _ended(asked, OperationOutcome.REJECTED, "at_host")
        elif caller.person_id is None or await self._strong(caller.person_id) is not False:
            return None
        else:
            recorded = await self._bindings.operation(journal_id(caller.person_id, asked.id))
            done = (self._replayed(recorded, asked) if recorded is not None
                    else _ended(asked, OperationOutcome.DENIED, "no_second_factor"))
        return answer(done.outcome, done, self._clock())

    async def submit(
        self, caller: Caller, asked: RegisterAsked,
    ) -> OperationAnswer[ManagementOperation]:
        """Carry `asked` out as the caller, or answer what became of it when sent before. One left
        incomplete goes on when it is sent again."""
        observed_at = self._clock()
        if caller.kind is not CallerKind.PERSON or caller.person_id is None:
            return answer(OperationOutcome.UNAVAILABLE, None, observed_at)
        refused = await self.refused_first(caller, asked)
        if refused is not None:
            return refused
        key = journal_id(caller.person_id, asked.id)
        try:
            listed, _ = await list_own_sessions(
                caller, bindings=self._bindings, sessions=self._sessions)
            signed_in = (listed.status is OutcomeStatus.COMPLETE
                         and await self._strong(caller.person_id) is True)
            async with self._bindings.mutation():
                recorded = await self._bindings.operation(key)
                if recorded is not None and not self._goes_on(recorded, asked):
                    done = self._replayed(recorded, asked)
                elif not signed_in:
                    done = _ended(asked, OperationOutcome.UNAVAILABLE)
                else:
                    done = await self._carry_out(caller, caller.person_id, asked, key, recorded)
        except Exception as exc:  # noqa: BLE001 — the journal says whether anything was begun
            log.error("registration not finished: error=%s", type(exc).__name__)
            done = await self._after_failure(asked, key)
        return answer(done.outcome, done, observed_at)

    async def get(self, caller: Caller, *, operation_id: str) -> Read[ManagementOperation]:
        """Read back one of the caller's own registrations."""
        observed_at = self._clock()
        if caller.kind is not CallerKind.PERSON or caller.person_id is None:
            return operation_read(ReadOutcome.UNAVAILABLE, None, observed_at)
        found, record = await _recorded(self._bindings, caller.person_id, operation_id)
        if record is None or record.kind != _REGISTERED:
            found = ReadOutcome.NOTHING_FOUND if found is ReadOutcome.OK else found
            return operation_read(found, None, observed_at)
        return operation_read(
            found, _of_registration(record, UUID(operation_id)), observed_at)

    async def _strong(self, person: str) -> bool | None:
        """Whether `person` has a passkey or a second factor; None when that is unknown."""
        outcome, strong = await self._sessions.strong_proofs(external_id=person)
        if outcome.status is OutcomeStatus.DENIED:
            return False
        return None if strong is None else bool(strong)

    # --- what became of it ------------------------------------------------

    @staticmethod
    def _same(record: OperationRecord, asked: RegisterAsked) -> bool:
        held = record.snapshot
        if record.kind != _REGISTERED:
            return False
        if "asked" in held:  # refused before the boundary had it
            return bool(held["asked"] == [asked.platform, asked.native_id, asked.resource])
        account = held["account"]
        return ((account["platform"], account["value"]) == (asked.platform, asked.native_id)
                and id_named(_scope_from(held["scope"])) == asked.resource)

    def _goes_on(self, record: OperationRecord, asked: RegisterAsked) -> bool:
        return record.state is not OperationJournalState.COMPLETE and self._same(record, asked)

    def _replayed(self, record: OperationRecord, asked: RegisterAsked) -> ManagementOperation:
        return (_of_registration(record, asked.id) if self._same(record, asked)
                else _ended(asked, OperationOutcome.REJECTED, "operation_conflict"))

    async def _after_failure(self, asked: RegisterAsked, key: str) -> ManagementOperation:
        try:
            record = await self._bindings.operation(key)
        except Exception:  # noqa: BLE001 — whether it was begun is unknown
            return _ended(asked, OperationOutcome.UNCERTAIN)
        return (_ended(asked, OperationOutcome.UNAVAILABLE) if record is None
                else self._replayed(record, asked))

    async def _refuse(
        self, person: str, asked: RegisterAsked, key: str, outcome: OperationOutcome,
        reason: ManagementRejection,
    ) -> ManagementOperation:
        """End it with nothing applied. The id is spent."""
        written = await self._bindings.record_operation(OperationRecord(
            key, _REGISTERED, OperationJournalState.COMPLETE, MappingProxyType({}),
            outcome=outcome.value, detail=reason, actor=person,
            snapshot=MappingProxyType({
                "asked": [asked.platform, asked.native_id, asked.resource]})))
        record = await self._bindings.operation(key)
        if written.status is not OutcomeStatus.COMPLETE or record is None:
            return _ended(asked, OperationOutcome.UNAVAILABLE)
        return _of_registration(record, asked.id)

    # --- carrying it out --------------------------------------------------

    async def _carry_out(
        self, caller: Caller, person: str, asked: RegisterAsked, key: str,
        begun: OperationRecord | None,
    ) -> ManagementOperation:
        """Decide and apply under the lock the caller of this holds."""
        _, reach = await read_reach(caller, topology=self._topology, authority=self._authority)
        if reach is None:
            return _ended(asked, OperationOutcome.UNAVAILABLE)
        place = reach.find(asked.resource)
        scope = None if place is None else scope_of(place.address)
        if (place is None or scope is None or place.retired
                or place.address.kind is not ResourceKind.GROUP_ROOM
                or Action.MANAGE_MEMBERS not in place.actions):
            # One answer, whether it is out of reach, not theirs to change or not there at all.
            return (_of_registration(begun, asked.id) if begun is not None
                    else await self._refuse(
                        person, asked, key, OperationOutcome.DENIED, "not_allowed"))
        if begun is not None:
            new = str(begun.snapshot["person_id"])
            account = frozenset(map(_ident_from, begun.snapshot["identifiers"]))
        else:
            # Whether somebody has the account is told only of one that was seen here.
            seen = await self._seen(place, asked)
            if isinstance(seen, str):
                return await self._refuse(person, asked, key, OperationOutcome.REJECTED, seen)
            if seen is None:
                return _ended(asked, OperationOutcome.UNAVAILABLE)
            new, account = f"person_{uuid4().hex[:20]}", seen
        outcome = await self._human.commit(_registration(
            key, person, scope, new, account, asked.native_id))
        record = await self._bindings.operation(key)
        if record is not None:
            return _of_registration(record, asked.id)
        if outcome.status is OutcomeStatus.DENIED and outcome.detail in _TAKEN:
            return await self._refuse(
                person, asked, key, OperationOutcome.REJECTED, "already_registered")
        if outcome.status is OutcomeStatus.DENIED:
            return await self._refuse(
                person, asked, key, OperationOutcome.DENIED, "not_allowed")
        return _ended(asked, OperationOutcome.UNAVAILABLE)

    async def _seen(
        self, place: ReachedResource, asked: RegisterAsked,
    ) -> frozenset[Identifier] | ManagementRejection | None:
        """The account by every id the room's member list has of it; None when no list was read."""
        platform, chat = address_parts(place.address)
        if platform != asked.platform:
            return "no_such_account"
        key = list_key(platform, chat)
        found = None if self._lists is None else (await self._lists.newest({key})).get(key)
        if found is None:
            return None
        forms = next((one for one in found.strangers if asked.native_id in one), None)
        if forms is None:
            bound = await self._bindings.resolve(platform, asked.native_id)
            return ("already_registered" if bound is not None and bound.person_id in found.people
                    else "no_such_account")
        account = _typed_forms(platform, forms)
        return account if any(i.value == asked.native_id for i in account) else "no_such_account"


def _registration(
    key: str, person: str, scope: Scope, new: str, account: frozenset[Identifier], named: str,
) -> Operation:
    return Operation(
        operation_id=key, kind=_REGISTERED,
        actor=Actor(ActorKind.OPERATOR, person_id=person, scope=scope),
        target=Target(TargetKind.ACCOUNT, account=next(i for i in account if i.value == named)),
        payload=AccountRegistration(person_id=new, scope=scope, identifiers=account),
        # Nobody has it: an account that somebody took meanwhile has a revision of its own.
        observed_revisions={"ownership": "unbound", "authority": "read-at-commitment"})


async def _recorded(
    bindings: BindingStore, actor: str, operation_id: str,
) -> tuple[ReadOutcome, OperationRecord | None]:
    try:
        key = journal_id(actor, UUID(operation_id))
    except ValueError:
        return ReadOutcome.NOTHING_FOUND, None
    try:
        record = await bindings.operation(key)
    except Exception as exc:  # noqa: BLE001 — fail closed as unavailable
        log.error("identity operation record not read: error=%s", type(exc).__name__)
        return ReadOutcome.UNAVAILABLE, None
    return (ReadOutcome.NOTHING_FOUND if record is None else ReadOutcome.OK), record


class SuspendOperations:
    """Suspends an identity for the operator at the host, whose credential is the authority: no
    statement gives anybody this."""

    def __init__(
        self, *, services: ManagedServices, clock: Callable[[], datetime] = now_utc,
    ) -> None:
        self._bindings, self._registration = services.bindings, services.registration
        self._access, self._clock = services.access, clock

    async def submit(
        self, caller: Caller, asked: SuspendAsked,
    ) -> OperationAnswer[ManagementOperation]:
        """`complete` once Nora's record, which every door asks, says that they are suspended."""
        observed_at = self._clock()
        if caller.kind is not CallerKind.OPERATOR:
            return answer(OperationOutcome.UNAVAILABLE, None, observed_at)
        if self._access.is_file_backend:
            done = self._ended(asked, OperationOutcome.REJECTED, "at_host")
            return answer(done.outcome, done, observed_at)
        key = journal_id(OPERATOR_ACTOR, asked.id)
        try:
            recorded = await self._bindings.operation(key)
            done = (self._replayed(recorded, asked) if recorded is not None
                    else await self._carry_out(asked, key))
        except OperationConflictError:
            done = self._ended(asked, OperationOutcome.REJECTED, "operation_conflict")
        except Exception as exc:  # noqa: BLE001 — it may have been written
            log.error("suspension not finished: error=%s", type(exc).__name__)
            done = self._ended(asked, OperationOutcome.UNCERTAIN)
        return answer(done.outcome, done, observed_at)

    async def get(self, caller: Caller, *, operation_id: str) -> Read[ManagementOperation]:
        """Read back one of the operator's suspensions."""
        observed_at = self._clock()
        if caller.kind is not CallerKind.OPERATOR:
            return operation_read(ReadOutcome.UNAVAILABLE, None, observed_at)
        found, record = await _recorded(self._bindings, OPERATOR_ACTOR, operation_id)
        if record is None or record.kind != _SUSPENDED:
            found = ReadOutcome.NOTHING_FOUND if found is ReadOutcome.OK else found
            return operation_read(found, None, observed_at)
        return operation_read(found, self._of(record, UUID(operation_id)), observed_at)

    @staticmethod
    def _ended(
        asked: SuspendAsked, outcome: OperationOutcome, reason: ManagementRejection | None = None,
    ) -> ManagementOperation:
        return ManagementOperation(asked.id, SUSPEND, asked.subject, outcome, reason)

    @staticmethod
    def _of(record: OperationRecord, operation_id: UUID) -> ManagementOperation:
        return ManagementOperation(
            operation_id, SUSPEND, record.snapshot["target_person"],
            OperationOutcome(record.outcome), REASONS.get(record.detail),
            recorded_at=record.recorded_at)

    def _replayed(self, record: OperationRecord, asked: SuspendAsked) -> ManagementOperation:
        held = record.snapshot
        same = record.kind == _SUSPENDED and (
            held.get("target_person"), held.get("why")) == (asked.subject, asked.why)
        return (self._of(record, asked.id) if same
                else self._ended(asked, OperationOutcome.REJECTED, "operation_conflict"))

    async def _carry_out(self, asked: SuspendAsked, key: str) -> ManagementOperation:
        person = await self._bindings.person(asked.subject)
        # An id that was linked into another identity is nobody's: it would tell of the link.
        if person is None or person.person_id != asked.subject or (
                await self._bindings.canonical_person(asked.subject) != asked.subject):
            return await self._no_such_subject(asked, key)
        outcome: Outcome = await self._registration.apply(Operation(
            operation_id=key, kind=_SUSPENDED,
            actor=Actor(ActorKind.INSTALLATION, person_id=OPERATOR_ACTOR),
            target=Target(TargetKind.PERSON, person_id=asked.subject),
            payload=LifecycleAction(reason=asked.why),
            observed_revisions={
                "identity": str(person.revision), "authority": "the-operator's-credential"}))
        record = await self._bindings.operation(key)
        if record is not None:
            done = self._replayed(record, asked)
        elif outcome.status is OutcomeStatus.COMPLETE:
            return self._ended(asked, OperationOutcome.UNCERTAIN)
        else:  # the record of the person moved on meanwhile, or could not be reached
            return self._ended(asked, OperationOutcome.UNAVAILABLE)
        if done.outcome is OperationOutcome.COMPLETE and (
                await self._bindings.person_lifecycle(asked.subject)
                is not PersonLifecycle.SUSPENDED):
            return replace(done, outcome=OperationOutcome.UNCERTAIN)
        return done

    async def _no_such_subject(self, asked: SuspendAsked, key: str) -> ManagementOperation:
        written = await self._bindings.record_operation(OperationRecord(
            key, _SUSPENDED, OperationJournalState.COMPLETE, MappingProxyType({}),
            outcome=OperationOutcome.REJECTED.value, detail="no_such_subject",
            actor=OPERATOR_ACTOR, snapshot=MappingProxyType({
                "kind": _SUSPENDED, "target_person": asked.subject, "why": asked.why})))
        record = await self._bindings.operation(key)
        if written.status is not OutcomeStatus.COMPLETE or record is None:
            return self._ended(asked, OperationOutcome.UNAVAILABLE)
        return self._of(record, asked.id)
