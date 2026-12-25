"""The `management` operations «grant» and «retract»: a signed-in person writes a statement, or
takes back what was written, through the one management boundary.

Every statement a decision needs is read under the gate every change to access takes, once every
earlier change is in the record, so nothing it rests on can move before the effect."""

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
    ResourceRegistry,
    Statement,
    StatementRefusal,
    Subject,
    Verdict,
    authored,
    evaluate,
)
from nora.domain.api import (
    Caller,
    CallerKind,
    OperationAnswer,
    OperationOutcome,
    Read,
    ReadOutcome,
)
from nora.domain.authentication import HeldProof
from nora.domain.managed import (
    MembershipState,
    OperationJournalState,
    OperationRecord,
    Outcome,
    OutcomeStatus,
    PersonLifecycle,
)
from nora.domain.management import (
    AccessChange,
    Actor,
    ActorKind,
    Delegation,
    Operation,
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
    id_named,
    read_reach,
    readable_actions,
    revision_of,
    scope_of,
)
from nora.people.app.proof_records import held_by, holds_management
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
    #: Which of the subject's strong proofs they said are theirs; None when they were not asked.
    their_proofs: frozenset[str] | None = None

    def __post_init__(self) -> None:
        if not self.actions or len({a in MANAGEMENT_ACTIONS for a in self.actions}) != 1:
            raise ValueError("a statement operation names actions of one class")

    @property
    def management(self) -> bool:
        return self.actions <= MANAGEMENT_ACTIONS

    @property
    def gives_management(self) -> bool:
        return self.management and self.kind == GRANT and self.effect is Effect.ALLOW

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
    #: The subject's strong proofs, for whoever has to ask them which are theirs.
    proofs: tuple[HeldProof, ...] | None = None

    @property
    def final(self) -> bool:
        """Whether its id is spent: not when it could not be checked, or proof was wanting."""
        return (self.outcome is not OperationOutcome.UNAVAILABLE
                and self.reason not in ("no_second_factor", "subject_proofs_unconfirmed"))


@dataclass(frozen=True)
class _OthersHeld:
    """The subject holds proofs they did not say are theirs. Those go before anything is given,
    and outside the gate, for the service that holds them may be slow."""


@dataclass(frozen=True)
class _Proof:
    """What the sign-in service says, asked before the gate is taken; None is unknown."""

    signed_in: bool
    caller: bool | None
    #: Of whom may manage more afterwards; true where nobody else does.
    subject: bool | None
    #: Each one that person holds; None is unknown, or nobody manages more afterwards.
    held: tuple[HeldProof, ...] | None = None


@dataclass(frozen=True)
class _Change:
    """The statements as they stand and as the change leaves them, and what they say."""

    subject: Subject
    #: The subject's own id, then those merged into it; None is *anyone*, empty is nobody.
    ids: tuple[str, ...] | None
    place: ResourceAddress
    readable: frozenset[Action]
    before: frozenset[Statement]
    after: frozenset[Statement]
    registry: ResourceRegistry

    def of_subject(self, statement: Statement) -> bool:
        if isinstance(statement.subject, Identity):
            return self.ids is not None and statement.subject.id in self.ids
        return self.ids is None

    def revision_in(self, statements: frozenset[Statement]) -> str:
        """Names what `statements` say of the subject there, as far as the caller may read."""
        return revision_of(
            item for item in statements if item.resource == self.place
            and item.action in self.readable and self.of_subject(item))

    def may(
        self, who: Subject, action: Action, statements: frozenset[Statement],
        where: ResourceAddress,
    ) -> bool:
        """What the statements say of `who`, suspended or not."""
        sender = who if isinstance(who, Identity) else None
        question = Question(sender, False, action, where)
        return evaluate(question, statements, self.registry) is Verdict.ALLOWED

    def still(self, asked: StatementAsked) -> tuple[str, ...] | None:
        """The asked actions something allows even so; None when no allow was taken back."""
        if asked.kind != RETRACT or asked.effect is not Effect.ALLOW or self.after == self.before:
            return None
        return tuple(sorted(action.value for action in asked.actions
                            if self.may(self.subject, action, self.after, self.place)))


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
        self, *, services: ManagedServices, sessions: SessionAuthority,
        clock: Callable[[], datetime] = _now_utc,
    ) -> None:
        self._bindings = services.bindings
        self._statements = services.statements
        self._topology = services.topology
        self._authority = services.authority
        self._human = HumanManagement(
            services.bindings, services.registry, services.registration, services.authority,
            services.scoped_profile)
        self._sessions = sessions
        self._proofs = services.proofs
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
            first = await self._gives_first(asked, key)
            found = await self._decide(caller, caller.person_id, asked, key)
            if isinstance(found, _OthersHeld) and await self._leave_only_theirs(asked):
                found = await self._decide(caller, caller.person_id, asked, key)
            done = _ended(asked, _unavailable()) if isinstance(found, _OthersHeld) else found
            if first and done.outcome in (OperationOutcome.COMPLETE, OperationOutcome.INCOMPLETE):
                # One that was being added meanwhile shows only now; from here on it takes one
                # of theirs to add another.
                await self._leave_only_theirs(asked)
        except Exception as exc:  # noqa: BLE001 — the journal says whether anything was begun
            log.error("access change not finished: error=%s", type(exc).__name__)
            done = await self._after_failure(asked, key)
        return answer(done.outcome, done, observed_at)

    async def _decide(
        self, caller: Caller, person: str, asked: StatementAsked, key: str,
    ) -> ManagementOperation | _OthersHeld:
        proof = await self._proof(caller, person, asked)
        async with self._bindings.mutation():
            recorded = await self._bindings.operation(key)
            return (self._replayed(recorded, asked) if recorded is not None
                    else await self._carry_out(caller, person, asked, key, proof))

    async def refused_first(
        self, caller: Caller, asked: StatementAsked,
    ) -> OperationAnswer[ManagementOperation] | None:
        """The refusal of somebody with no passkey and no second factor, whom no fresh proof
        would help. Nothing is recorded, so the same id may be sent once they have one. What
        was sent before is answered as it ended."""
        if caller.person_id is None or await self._second_factor(caller.person_id) is not False:
            return None
        recorded = await self._bindings.operation(journal_id(caller.person_id, asked.id))
        done = (self._replayed(recorded, asked) if recorded is not None
                else _ended(asked, _denied("no_second_factor")))
        return answer(done.outcome, done, self._clock())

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

    async def _proof(self, caller: Caller, person: str, asked: StatementAsked) -> _Proof:
        listed, _ = await list_own_sessions(
            caller, bindings=self._bindings, sessions=self._sessions)
        other = (asked.subject_id if asked.management and not asked.narrows
                 and asked.subject_id != person else None)
        return _Proof(
            listed.status is OutcomeStatus.COMPLETE, await self._second_factor(person),
            True if other is None else await self._second_factor(other),
            await self._held(other) if other is not None and asked.gives_management else None)

    async def _held(self, person: str) -> tuple[HeldProof, ...] | None:
        """Each strong proof `person` holds under any of their ids; None when that is unknown."""
        if self._proofs is None:
            return None
        _, held = await held_by(self._bindings, self._proofs, person)
        return held

    async def _gives_first(self, asked: StatementAsked, key: str) -> bool:
        """Whether this is the first request to give the subject anything to manage."""
        return (asked.their_proofs is not None and asked.subject_id is not None
                and await self._bindings.operation(key) is None
                and await holds_management(
                    self._bindings, self._statements, asked.subject_id) is False)

    async def _leave_only_theirs(self, asked: StatementAsked) -> bool:
        """End the subject's sessions, then remove what is not theirs; whether none is left."""
        subject, theirs = asked.subject_id, asked.their_proofs
        held = None if subject is None else await self._held(subject)
        if self._proofs is None or subject is None or theirs is None or held is None:
            return False
        others = [proof for proof in held if proof.id not in theirs]
        if not others:
            return True
        if len(others) == len(held) or not await self._end_sessions(subject):
            return False
        for proof in others:
            await self._proofs.remove(proof.holder, proof.id)
        left = await self._held(subject)
        gone = left is not None and all(proof.id in theirs for proof in left)
        log.log(logging.INFO if gone else logging.ERROR,
                "proofs nobody confirmed: removed=%s before a first management action", gone)
        return gone

    async def _end_sessions(self, person: str) -> bool:
        """Whether every session of `person` is over."""
        ended = True
        for external_id in await self._bindings.identity_ids(person) or (person,):
            outcome, live = await self._sessions.list_sessions(external_id=external_id)
            if live is None:
                ended &= outcome.status is OutcomeStatus.DENIED and external_id != person
                continue
            for session in live:
                over = await self._sessions.end_session(
                    external_id=external_id, session_id=session.session_id)
                ended &= over.status is OutcomeStatus.COMPLETE
        return ended

    async def _second_factor(self, person: str) -> bool | None:
        """Whether `person` has a passkey or a second factor; None when that is unknown."""
        outcome, strong = await self._sessions.strong_proofs(external_id=person)
        if outcome.status is OutcomeStatus.DENIED:
            return False
        return None if strong is None else bool(strong.kinds)

    def _replayed(self, record: OperationRecord, asked: StatementAsked) -> ManagementOperation:
        """The record this id already has, or a conflict when it was for another effect."""
        held = record.snapshot
        same = record.kind == asked.journaled and all(
            held.get(name) == value for name, value in asked.snapshot().items())
        if same and asked.resource == (
                held.get("resource") or id_named(_scope_from(held["target_scope"]))):
            return _from_record(record, asked.id)
        return _ended(asked, _rejected("operation_conflict"))

    async def _after_failure(self, asked: StatementAsked, key: str) -> ManagementOperation:
        """Nothing was begun when the journal answers and holds nothing; else what it holds."""
        try:
            record = await self._bindings.operation(key)
            if record is not None:
                return self._replayed(record, asked)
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
        self, caller: Caller, person: str, asked: StatementAsked, key: str, proof: _Proof,
    ) -> ManagementOperation | _OthersHeld:
        """Decide and apply under the gate the caller of this holds."""
        # An earlier change that is not in the record yet would slip past everything read here.
        if not proof.signed_in or not await self._authority.statements_settled():
            return _ended(asked, _unavailable())
        _, reach = await read_reach(caller, topology=self._topology, authority=self._authority)
        if reach is None:
            return _ended(asked, _unavailable())
        place = reach.find(asked.resource)
        scope = None if place is None else scope_of(place.address)
        needed = Action.DELEGATE if asked.management else Action.MANAGE_GRANTS
        if place is None or scope is None or place.retired or needed not in place.actions:
            # One answer, whether it is out of reach, not theirs to change or not there at all.
            return await self._refuse(person, asked, key, _denied("not_allowed"))
        change = await self._change(asked, reach, place)
        refused = (await self._refusal(person, asked, change, proof, reach)
                   or self._unconfirmed(person, asked, change, proof))
        if isinstance(refused, _OthersHeld):
            return refused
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
        # Whoever changed what they manage may read another set of statements from now on.
        own = asked.management and asked.subject_id == person
        now = None if own else change.revision_in(change.after)
        return replace(done, still=change.still(asked), revision=now)

    async def _change(
        self, asked: StatementAsked, reach: Reach, place: ReachedResource,
    ) -> _Change:
        """The one read of the statements everything here is decided on."""
        ids = (None if asked.subject_id is None
               else await self._bindings.identity_ids(asked.subject_id) or ())
        before = frozenset(await self._statements.all_statements())
        change = frozenset(
            Statement(asked.subject, action, place.address, asked.effect, authored())
            for action in asked.actions)
        return _Change(
            asked.subject, ids, place.address, readable_actions(place, reach), before,
            before | change if asked.kind == GRANT else before - change,
            await self._topology.registry())

    # --- why it is refused ------------------------------------------------

    async def _refusal(
        self, person: str, asked: StatementAsked, change: _Change, proof: _Proof, reach: Reach,
    ) -> _Refused | None:
        """Why the caller, who holds the action it needs there, may not make this change."""
        if proof.caller is not True:
            return _unavailable() if proof.caller is None else _denied("no_second_factor")
        if isinstance(asked.subject, Identity) and asked.subject.id != person and (
                not await self._known(asked.subject, change, reach)):
            return _rejected("no_such_subject")
        now = change.revision_in(change.before)
        if now != asked.revision:
            return _rejected("stale_revision", now)
        if proof.subject is not True:
            return (_unavailable() if proof.subject is None
                    else _rejected("subject_without_second_factor"))
        if asked.management and asked.narrows:
            return await self._lock_out(person, asked, change)
        return None

    def _unconfirmed(
        self, person: str, asked: StatementAsked, change: _Change, proof: _Proof,
    ) -> _Refused | _OthersHeld | None:
        """Why a first management action waits for the subject to say which proofs are theirs."""
        if not asked.gives_management or asked.subject_id in (None, person) or any(
                item.effect is Effect.ALLOW and item.action in MANAGEMENT_ACTIONS
                and change.of_subject(item) for item in change.before):
            return None
        if proof.held is None:
            return _unavailable()
        theirs = {held.id for held in proof.held} & (asked.their_proofs or frozenset())
        if not theirs:
            return replace(_rejected("subject_proofs_unconfirmed"), proofs=proof.held)
        return None if len(theirs) == len(proof.held) else _OthersHeld()

    async def _known(self, subject: Identity, change: _Change, reach: Reach) -> bool:
        """A member within reach, or who holds a statement the caller may read there."""
        if not change.ids or change.ids[0] != subject.id:
            return False  # a merged id is nobody: it would tell of the link
        places = {item.address: readable_actions(item, reach) for item in reach.resources}
        if any(change.of_subject(item) and item.action in places.get(item.resource, ())
               for item in change.before):
            return True
        for held in await self._bindings.memberships_for(subject.id):
            if (held.state is MembershipState.MEMBER
                    and await self._topology.address_of(held.scope) in places):
                return True
        return False

    async def _lock_out(
        self, person: str, asked: StatementAsked, change: _Change,
    ) -> _Refused | None:
        """Refuse to leave a unit without a delegate, or the caller unasked with nothing there."""
        delegates = [
            Identity(who) for who in sorted({
                s.subject.id for s in change.before
                if s.action is Action.DELEGATE and isinstance(s.subject, Identity)})
            if await self._bindings.person_lifecycle(who) is PersonLifecycle.ACTIVE
        ]

        def kept(statements: frozenset[Statement], unit: ResourceAddress) -> bool:
            return any(change.may(who, Action.DELEGATE, statements, unit) for who in delegates)

        for unit in change.registry.registered():
            if (unit.address.kind is ResourceKind.UNIT and not unit.retired
                    and kept(change.before, unit.address)
                    and not kept(change.after, unit.address)):
                return _rejected("last_administrator")
        if (asked.subject_id == person and asked.kind == RETRACT and not asked.confirmed
                and not any(change.may(asked.subject, action, change.after, change.place)
                            for action in MANAGEMENT_ACTIONS)):
            return _rejected("own_last_management_action")
        return None


def _ended(asked: StatementAsked, refused: _Refused) -> ManagementOperation:
    return ManagementOperation(
        asked.id, asked.kind, asked.subject_id or "anyone", refused.outcome, refused.reason,
        revision=refused.revision, proofs=refused.proofs)


def _from_record(record: OperationRecord, operation_id: UUID) -> ManagementOperation:
    """The record as its actor reads it: one still open is finished by reconciliation."""
    closed = record.state is OperationJournalState.COMPLETE
    outcome = OperationOutcome(record.outcome) if closed else OperationOutcome.INCOMPLETE
    reason = REASONS.get(record.detail)
    if outcome is OperationOutcome.DENIED and reason is None:
        reason = "not_allowed"  # the boundary refused it on replay, in its own words
    return ManagementOperation(
        operation_id, _KINDS[record.kind], record.snapshot["subject"] or "anyone",
        outcome, reason, recorded_at=record.recorded_at)
