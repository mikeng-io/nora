"""The `management` operations «grant» and «retract»: a signed-in person writes a statement, or
takes back what was written, through the one management boundary.

Everything a decision needs is read under the gate every change to access takes, so nothing it
rests on can move before the effect."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from types import MappingProxyType
from uuid import UUID

from nora.domain.access_contract import (
    MANAGEMENT_ACTIONS,
    Action,
    Effect,
    Identity,
    Question,
    ResourceAddress,
    ResourceKind,
    Statement,
    StatementRefusal,
    Subject,
    authored,
    evaluate,
)
from nora.domain.access_contract import (
    Verdict as ContractVerdict,
)
from nora.domain.api import (
    Caller,
    CallerKind,
    OperationAnswer,
    OperationOutcome,
    Read,
    ReadOutcome,
)
from nora.domain.managed import (
    AccessQuestion,
    MembershipState,
    OperationJournalState,
    OperationRecord,
    Outcome,
    OutcomeStatus,
    PersonLifecycle,
    Verdict,
)
from nora.domain.managed_ports import StatementReads, SubjectsAsked
from nora.domain.management import (
    AccessChange,
    Actor,
    ActorKind,
    Delegation,
    Operation,
    Scope,
    Target,
    TargetKind,
)
from nora.people.app.authentication import list_own_sessions
from nora.people.app.managed import ManagedServices
from nora.people.app.managed_ops import _scope_from
from nora.people.app.management_invocation import HumanManagement
from nora.people.app.management_reach import (
    Reach,
    ReachedResource,
    read_reach,
    readable_actions,
    resource_id,
    revision_of,
    scope_of,
)
from nora.people.app.session_operations import (
    REASONS,
    ManagementOperation,
    ManagementRejection,
    answer,
    journal_id,
    operation_read,
)
from nora.people.domain.sessions import SessionAuthority

log = logging.getLogger("nora.people.grant_operations")

GRANT = "grant"
RETRACT = "retract"
#: The boundary's kind of each request, by whether it writes a management action.
_JOURNALED = MappingProxyType({
    (GRANT, False): "grant_access", (RETRACT, False): "revoke_access",
    (GRANT, True): "delegate", (RETRACT, True): "revoke_delegation",
})
_KINDS = MappingProxyType({journaled: kind for (kind, _), journaled in _JOURNALED.items()})
_STILL = "still:"
_INVALID = frozenset(reason.value for reason in StatementRefusal)


@dataclass(frozen=True)
class StatementAsked:
    """One request: write the statement, or take back what somebody wrote of it. `actions` are
    all access actions or all management actions; `revision` is what the caller saw stand."""

    id: UUID
    kind: str
    effect: Effect
    subject: Subject
    actions: frozenset[Action]
    resource: str
    revision: str
    confirmed: bool = False

    def __post_init__(self) -> None:
        if not self.actions or len({a in MANAGEMENT_ACTIONS for a in self.actions}) != 1:
            raise ValueError("a statement operation names actions of one class")

    @property
    def management(self) -> bool:
        return self.actions <= MANAGEMENT_ACTIONS

    @property
    def journaled(self) -> str:
        return _JOURNALED[(self.kind, self.management)]

    @property
    def narrows(self) -> bool:
        """Whether somebody may be allowed less afterwards."""
        return (self.kind == GRANT) is (self.effect is Effect.DENY)

    @property
    def subject_id(self) -> str | None:
        return self.subject.id if isinstance(self.subject, Identity) else None

    def snapshot(self) -> dict[str, object]:
        """The effect asked for, as the boundary journals one it applies."""
        return {"kind": self.journaled, "effect": self.effect.value, "subject": self.subject_id,
                "actions": sorted(action.value for action in self.actions)}


@dataclass(frozen=True)
class _Refused:
    outcome: OperationOutcome
    reason: ManagementRejection | None = None
    revision: str | None = None

    @property
    def final(self) -> bool:
        """Whether its id is spent: not when it could not be checked, or proof was wanting."""
        return (self.outcome is not OperationOutcome.UNAVAILABLE
                and self.reason != "no_second_factor")


def _unavailable() -> _Refused:
    return _Refused(OperationOutcome.UNAVAILABLE)


def _denied(reason: ManagementRejection) -> _Refused:
    return _Refused(OperationOutcome.DENIED, reason)


def _rejected(reason: ManagementRejection, revision: str | None = None) -> _Refused:
    return _Refused(OperationOutcome.REJECTED, reason, revision)


def _refusal_of(outcome: Outcome) -> _Refused:
    """What the boundary's own refusal is called here; why it could not be made is not said."""
    if outcome.status is not OutcomeStatus.DENIED:
        return _unavailable()
    if outcome.detail in _INVALID:
        return _rejected("invalid_statement")
    if outcome.detail == "operator-self-promotion":
        return _denied("own_management")
    return _denied("not_allowed")


def _now_utc() -> datetime:
    return datetime.now(UTC)


class GrantOperations:
    """Writes and takes back statements for the caller, and reads their record of it back."""

    def __init__(
        self, *, services: ManagedServices, reads: StatementReads, sessions: SessionAuthority,
        clock: Callable[[], datetime] = _now_utc,
    ) -> None:
        self._bindings = services.bindings
        self._statements = services.statements
        self._topology = services.topology
        self._authority = services.authority
        self._human = HumanManagement(
            services.bindings, services.registry, services.registration, services.authority,
            services.scoped_profile)
        self._reads = reads
        self._sessions = sessions
        self._clock = clock

    async def submit(
        self, caller: Caller, asked: StatementAsked,
    ) -> OperationAnswer[ManagementOperation]:
        """Carry `asked` out as the caller, or answer what became of it when sent before."""
        observed_at = self._clock()
        if caller.kind is not CallerKind.PERSON or caller.person_id is None:
            return answer(OperationOutcome.UNAVAILABLE, None, observed_at)
        key = journal_id(caller.person_id, asked.id)
        try:
            async with self._bindings.mutation():
                recorded = await self._bindings.operation(key)
                done = (await self._replayed(recorded, asked) if recorded is not None
                        else await self._carry_out(caller, caller.person_id, asked, key))
        except Exception as exc:  # noqa: BLE001 — the journal says whether anything was begun
            log.error("access change not finished: error=%s", type(exc).__name__)
            done = await self._after_failure(asked, key)
        return answer(done.outcome, done, observed_at)

    async def refused_first(
        self, caller: Caller, asked: StatementAsked,
    ) -> OperationAnswer[ManagementOperation] | None:
        """The refusal of somebody with no passkey and no second factor, whom no fresh proof
        would help. Nothing is recorded, so the same id may be sent once they have one."""
        if caller.person_id is None or await self._second_factor(caller.person_id) is not False:
            return None
        refused = _ended(asked, _denied("no_second_factor"))
        return answer(refused.outcome, refused, self._clock())

    async def get(self, caller: Caller, *, operation_id: str) -> Read[ManagementOperation]:
        """Read back one of the caller's own grants or retractions."""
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
            log.error("access change record not read: error=%s", type(exc).__name__)
            return operation_read(ReadOutcome.UNAVAILABLE, None, observed_at)
        if record is None or record.kind not in _KINDS or record.actor != caller.person_id:
            return operation_read(ReadOutcome.NOTHING_FOUND, None, observed_at)
        return operation_read(ReadOutcome.OK, _from_record(record, parsed), observed_at)

    # --- what became of it ------------------------------------------------

    async def _replayed(
        self, record: OperationRecord, asked: StatementAsked,
    ) -> ManagementOperation:
        """The record this id already has, or a conflict when it was for another effect."""
        held = record.snapshot
        same = record.kind == asked.journaled and all(
            held.get(name) == value for name, value in asked.snapshot().items())
        if same and asked.resource == await self._resource_of(record):
            return _from_record(record, asked.id)
        return _ended(asked, _rejected("operation_conflict"))

    async def _resource_of(self, record: OperationRecord) -> str | None:
        if "resource" in record.snapshot:
            return str(record.snapshot["resource"])
        address = await self._topology.address_of(_scope_from(record.snapshot["target_scope"]))
        return None if address is None else resource_id(address)

    async def _after_failure(self, asked: StatementAsked, key: str) -> ManagementOperation:
        """Nothing was begun when the journal answers and holds nothing; else what it holds."""
        try:
            record = await self._bindings.operation(key)
            if record is not None:
                return await self._replayed(record, asked)
        except Exception:  # noqa: BLE001 — whether it was begun is unknown
            return _ended(asked, _Refused(OperationOutcome.UNCERTAIN))
        return _ended(asked, _unavailable())

    async def _refuse(
        self, person: str, asked: StatementAsked, key: str, refused: _Refused,
    ) -> ManagementOperation:
        """End it with nothing applied, recorded unless it could not be checked or proved."""
        if refused.final:
            written = await self._bindings.record_operation(OperationRecord(
                key, asked.journaled, OperationJournalState.COMPLETE, MappingProxyType({}),
                outcome=refused.outcome.value, detail=refused.reason or "",
                snapshot=MappingProxyType({**asked.snapshot(), "resource": asked.resource}),
                actor=person,
            ))
            record = await self._bindings.operation(key)
            if written.status is not OutcomeStatus.COMPLETE or record is None:
                return _ended(asked, _unavailable())
            return replace(_from_record(record, asked.id), revision=refused.revision)
        return _ended(asked, refused)

    async def _carry_out(
        self, caller: Caller, person: str, asked: StatementAsked, key: str,
    ) -> ManagementOperation:
        """Decide and apply under the gate the caller of this holds."""
        listed, _ = await list_own_sessions(
            caller, bindings=self._bindings, sessions=self._sessions)
        _, reach = await read_reach(caller, topology=self._topology, authority=self._authority)
        if listed.status is not OutcomeStatus.COMPLETE or reach is None:
            return _ended(asked, _unavailable())
        place = reach.find(asked.resource)
        scope = None if place is None else scope_of(place.address)
        needed = Action.DELEGATE if asked.management else Action.MANAGE_GRANTS
        if place is None or scope is None or place.retired or needed not in place.actions:
            # One answer, whether it is out of reach, not theirs to change or not there at all.
            return await self._refuse(person, asked, key, _denied("not_allowed"))
        refused = await self._refusal(person, asked, reach, place)
        if refused is not None:
            return await self._refuse(person, asked, key, refused)
        payload = (
            Delegation(subject=asked.subject, actions=asked.actions, effect=asked.effect)
            if asked.management
            else AccessChange(effect=asked.effect, subject=asked.subject, actions=asked.actions))
        outcome = await self._human.commit(Operation(
            operation_id=key, kind=asked.journaled,
            actor=Actor(ActorKind.OPERATOR, person_id=person, scope=scope),
            target=Target(TargetKind.SCOPE, scope=scope), payload=payload,
            observed_revisions={"authority": asked.revision},
        ))
        record = await self._bindings.operation(key)
        if record is None:
            return await self._refuse(person, asked, key, _refusal_of(outcome))
        done = _from_record(record, asked.id)
        if done.outcome is not OperationOutcome.COMPLETE:
            return done
        return await self._told(caller, asked, record, scope, done)

    async def _told(
        self, caller: Caller, asked: StatementAsked, record: OperationRecord, scope: Scope,
        done: ManagementOperation,
    ) -> ManagementOperation:
        """A complete change with what is left to say of it; what cannot be told stays None."""
        try:
            if asked.kind == RETRACT and asked.effect is Effect.ALLOW:
                still = await self._still(asked, scope)
                if still is not None:
                    await self._bindings.update_operation(
                        replace(record, detail=_STILL + ",".join(still)))
                    done = replace(done, still=still)
            _, reach = await read_reach(
                caller, topology=self._topology, authority=self._authority)
            place = None if reach is None else reach.find(asked.resource)
            if reach is not None and place is not None and readable_actions(place, reach):
                done = replace(done, revision=await self._revision(asked, reach, place))
        except Exception as exc:  # noqa: BLE001 — the change stands; only the rest is untold
            log.error("access change made, rest untold: error=%s", type(exc).__name__)
        return done

    async def _still(self, asked: StatementAsked, scope: Scope) -> tuple[str, ...] | None:
        """The asked actions the subject is allowed there even so, None when that is unknown."""
        actions = sorted(asked.actions, key=lambda action: action.value)
        results = await self._authority.check_many(
            tuple(AccessQuestion(scope, asked.subject_id, action) for action in actions))
        if any(result.verdict not in (Verdict.ALLOWED, Verdict.DENIED) for result in results):
            return None
        return tuple(action.value for action, result in zip(actions, results, strict=True)
                     if result.verdict is Verdict.ALLOWED)

    # --- why it is refused ------------------------------------------------

    async def _refusal(
        self, person: str, asked: StatementAsked, reach: Reach, place: ReachedResource,
    ) -> _Refused | None:
        """Why the caller, who holds the action it needs there, may not make this change."""
        strong = await self._second_factor(person)
        if strong is not True:
            return _unavailable() if strong is None else _denied("no_second_factor")
        if isinstance(asked.subject, Identity) and not await self._known(
                asked.subject, person, reach):
            return _rejected("no_such_subject")
        now = await self._revision(asked, reach, place)
        if now != asked.revision:
            return _rejected("stale_revision", now)
        if not asked.management or not isinstance(asked.subject, Identity):
            return None
        if asked.kind == GRANT and asked.effect is Effect.ALLOW and asked.subject.id != person:
            ready = await self._second_factor(asked.subject.id)
            if ready is not True:
                return (_unavailable() if ready is None
                        else _rejected("subject_without_second_factor"))
        return await self._lock_out(person, asked, asked.subject, place)

    async def _second_factor(self, person: str) -> bool | None:
        """Whether `person` has a passkey or a second factor; None when that is unknown."""
        outcome, held = await self._sessions.second_factor(external_id=person)
        if outcome.status is OutcomeStatus.DENIED:
            return False
        return held if outcome.status is OutcomeStatus.COMPLETE else None

    async def _known(self, subject: Identity, person: str, reach: Reach) -> bool:
        """Themselves, a member within reach, or who holds a statement they may read there."""
        if subject.id == person:
            return True
        if await self._bindings.canonical_person(subject.id) != subject.id:
            return False  # a merged id is nobody: it would tell of the link
        within = {item.address for item in reach.resources}
        for held in await self._bindings.memberships_for(subject.id):
            if (held.state is MembershipState.MEMBER
                    and await self._topology.address_of(held.scope) in within):
                return True
        places = {item.address: readable_actions(item, reach) for item in reach.resources}
        asked = SubjectsAsked({place: actions for place, actions in places.items() if actions})
        return bool(await self._reads.statements_of(asked, (subject,)))

    async def _revision(
        self, asked: StatementAsked, reach: Reach, place: ReachedResource,
    ) -> str:
        question = SubjectsAsked({place.address: readable_actions(place, reach)})
        return revision_of(await self._reads.statements_of(question, (asked.subject,)))

    async def _lock_out(
        self, person: str, asked: StatementAsked, subject: Identity, place: ReachedResource,
    ) -> _Refused | None:
        """Refuse to leave a unit without a delegate, or the caller unasked with nothing there."""
        if not asked.narrows:
            return None
        before = frozenset(await self._statements.all_statements())
        change = frozenset(
            Statement(subject, action, place.address, asked.effect, authored())
            for action in asked.actions)
        after = before | change if asked.kind == GRANT else before - change
        registry = await self._topology.registry()

        def may(
            who: str, action: Action, statements: frozenset[Statement], where: ResourceAddress,
        ) -> bool:
            question = Question(Identity(who), False, action, where)
            return evaluate(question, statements, registry) is ContractVerdict.ALLOWED

        delegates = [
            who for who in sorted({
                s.subject.id for s in before
                if s.action is Action.DELEGATE and isinstance(s.subject, Identity)})
            if await self._bindings.person_lifecycle(who) is PersonLifecycle.ACTIVE
        ]
        for unit in registry.registered():
            if unit.address.kind is ResourceKind.UNIT and not unit.retired and any(
                may(who, Action.DELEGATE, before, unit.address) for who in delegates
            ) and not any(may(who, Action.DELEGATE, after, unit.address) for who in delegates):
                return _rejected("last_administrator")
        if subject.id == person and asked.kind == RETRACT and not asked.confirmed and not any(
                may(person, action, after, place.address) for action in MANAGEMENT_ACTIONS):
            return _rejected("own_last_management_action")
        return None


def _ended(asked: StatementAsked, refused: _Refused) -> ManagementOperation:
    return ManagementOperation(
        asked.id, asked.kind, asked.subject_id or "anyone", refused.outcome, refused.reason,
        revision=refused.revision)


def _from_record(record: OperationRecord, operation_id: UUID) -> ManagementOperation:
    """The record as its actor reads it: one still open is finished by reconciliation."""
    still = None
    if record.detail.startswith(_STILL):
        still = tuple(filter(None, record.detail.removeprefix(_STILL).split(",")))
    closed = record.state is OperationJournalState.COMPLETE
    return ManagementOperation(
        operation_id, _KINDS[record.kind], record.snapshot["subject"] or "anyone",
        OperationOutcome(record.outcome) if closed else OperationOutcome.INCOMPLETE,
        REASONS.get(record.detail), still, recorded_at=record.recorded_at)
