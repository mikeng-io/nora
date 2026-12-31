"""Journal intended effects before applying them and track pending steps across restarts. Replay
uses the stored commitment because authority was verified when the operation committed."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Any

from nora.domain.access_contract import (
    ANYONE,
    Action,
    Effect,
    Identity,
    Subject,
    statement_row,
)
from nora.domain.identity import Identifier
from nora.domain.managed import (
    CheckResult,
    ManagedAccount,
    OperationJournalState,
    OperationRecord,
    Outcome,
    OutcomeStatus,
    check_unavailable,
    denied,
    incomplete,
    unavailable,
)
from nora.domain.managed_ports import (
    BindingStore,
    IdentityRegistry,
    TopologySource,
)
from nora.domain.management import (
    AccessChange,
    AccountObservation,
    AccountRegistration,
    Delegation,
    LifecycleAction,
    Operation,
    ProfileEdit,
    RosterSync,
    Scope,
    ScopeKind,
    Unlink,
)
from nora.people.domain.statement_record import StatementRecord

#: A journaled store effect, produced LAZILY: a step replayed as already
#: done never builds the call it skips, so no coroutine is ever created
#: un-awaited.
StepEffect = Callable[[], Awaitable[Outcome]]
StepEffects = Callable[[], Iterable[Awaitable[Outcome]]]

#: The source of a place on a room's member list that an authored grant gave: by hand, or by
#: the import of an installation's files.
MEMBER_BY_HAND = "authored"

#: The management action a scoped operation requires of an OPERATOR actor,
#: revalidated live at commitment against the target scope.
_REQUIRED_PERMIT: MappingProxyType[str, Action] = MappingProxyType(
    {
        "grant_access": Action.MANAGE_GRANTS,
        "revoke_access": Action.MANAGE_GRANTS,
        "delegate": Action.DELEGATE,
        "revoke_delegation": Action.DELEGATE,
        "register_account": Action.MANAGE_MEMBERS,
        "update_profile": Action.MANAGE_MEMBERS,
    }
)

#: The kinds `AuthorityService` owns — reconcile routes on this.
_AUTHORITY_KINDS = frozenset(
    {"grant_access", "revoke_access", "delegate", "revoke_delegation", "sync_membership"}
)


async def bound_records(store: BindingStore, person_id: str) -> dict[str, ManagedAccount]:
    """The accounts bound to `person_id` now, by account id."""
    return {held.account_id: held for held in await store.bound_accounts((person_id,))}


async def _publication_refusal(
    store: BindingStore, *, people: Iterable[str | None], payload: object,
    account: Identifier | None = None, scope: Scope | None = None,
) -> Outcome | None:
    subjects = {person for person in people if person is not None}
    accounts = set() if account is None else {account}
    if isinstance(payload, AccountRegistration):
        subjects.add(payload.person_id)
    elif isinstance(payload, (AccessChange, Delegation)):
        if isinstance(payload.subject, Identity):
            subjects.add(payload.subject.id)
    elif isinstance(payload, Unlink):
        subjects.add(payload.expected_person)
    elif isinstance(payload, AccountObservation):
        # The group's claim: every identifier that already resolves names
        # a person the observation could enrich — each must be hold-free.
        accounts.update(payload.identifiers)
    elif isinstance(payload, RosterSync):
        accounts.update(payload.members)
        if payload.complete and scope is not None:
            subjects.update(member.person_id for member in await store.members_of(scope))
    for identifier in accounts:
        bound = await store.account_for(identifier.platform, identifier.kind, identifier.value)
        if bound is not None:
            subjects.add(bound.person_id)
    for person in subjects:
        if await store.identity_held(person) is not False:
            return unavailable("identity-publication-pending")
    return None


async def end_every_sign_in(
    bindings: BindingStore, registry: IdentityRegistry, person_id: str,
) -> Outcome:
    """End the person's sessions, then once more their client sign-ins: one may have been approved
    from a session that outlived the write which ended the others."""
    outcome = await registry.drop_sessions(external_id=person_id)
    if outcome.status is not OutcomeStatus.COMPLETE:
        return outcome
    return await bindings.end_client_sign_ins(person_id)


def _scope_snapshot(scope: Scope) -> dict[str, str]:
    return {"kind": scope.kind.value, "id": scope.id}


def _scope_from(snapshot: dict[str, str]) -> Scope:
    return Scope(ScopeKind(snapshot["kind"]), snapshot["id"])


def _ident_snapshot(ident: Identifier) -> dict[str, str]:
    return {"platform": ident.platform, "kind": ident.kind, "value": ident.value}


def _ident_from(snapshot: dict[str, str]) -> Identifier:
    return Identifier(
        platform=snapshot["platform"], kind=snapshot["kind"], value=snapshot["value"]
    )


def _subject_snapshot(subject: Subject) -> str | None:
    return None if subject is ANYONE else subject.id


def _subject_from(value: Any) -> Subject:
    if value is None:
        return ANYONE
    if isinstance(value, str):
        return Identity(value)
    raise ValueError("invalid subject snapshot")


def _op_snapshot(op: Operation) -> MappingProxyType[str, Any]:
    """The journaled effect — enough to rebuild the write side (the actor stands beside it)."""
    payload = op.payload
    snap: dict[str, Any] = {"kind": op.kind}
    if isinstance(payload, AccountObservation):
        snap["identifiers"] = [_ident_snapshot(i) for i in sorted(
            payload.identifiers, key=lambda i: (i.platform, i.kind, i.value))]
    elif isinstance(payload, AccountRegistration):
        snap["person_id"] = payload.person_id
        snap["scope"] = _scope_snapshot(payload.scope)
        snap["identifiers"] = [_ident_snapshot(i) for i in sorted(
            payload.identifiers, key=lambda i: (i.platform, i.kind, i.value))]
    elif isinstance(payload, RosterSync):
        snap["members"] = [_ident_snapshot(i) for i in sorted(
            payload.members, key=lambda i: (i.platform, i.kind, i.value))]
        snap["complete"] = payload.complete
        snap["collection"] = payload.collection
        snap["observed_ms"] = payload.observed_ms
        snap["service"] = op.actor.service_id
        snap["sync_source"] = "sync:" + json.dumps(
            [op.actor.service_id, payload.collection], separators=(",", ":"))
    elif isinstance(payload, (AccessChange, Delegation)):
        snap["effect"] = payload.effect.value
        snap["subject"] = _subject_snapshot(payload.subject)
        snap["actions"] = sorted(a.value for a in payload.actions)
    elif isinstance(payload, Unlink):
        snap["expected_person"] = payload.expected_person
        if payload.brought_by is not None:
            snap["brought_by"] = payload.brought_by
    elif isinstance(payload, LifecycleAction):
        snap["why"] = payload.reason
    elif isinstance(payload, ProfileEdit):
        snap["profile_scope"] = _scope_snapshot(payload.scope)
        snap["nickname"] = payload.nickname
    if op.target.account is not None:
        snap["account"] = _ident_snapshot(op.target.account)
    if op.target.person_id is not None:
        snap["target_person"] = op.target.person_id
    if op.target.scope is not None:
        snap["target_scope"] = _scope_snapshot(op.target.scope)
    return MappingProxyType(snap)


def _journaled(op: Operation, steps: tuple[str, ...]) -> OperationRecord:
    """The journal's record of an operation none of whose steps is done."""
    return OperationRecord(
        operation_id=op.operation_id,
        kind=op.kind,
        state=OperationJournalState.PENDING,
        steps=MappingProxyType(dict.fromkeys(steps, "pending")),
        snapshot=_op_snapshot(op),
        actor=op.actor.person_id,
    )


async def _record(
    store: BindingStore, op: Operation, steps: tuple[str, ...]
) -> OperationRecord | Outcome:
    """Journal the intended effect — an `Outcome` means it refused or could not answer."""
    record = _journaled(op, steps)
    outcome = await store.record_operation(record)
    return record if outcome.status is OutcomeStatus.COMPLETE else outcome


class _UndoneError(Exception):
    """Takes back what a change wrote; it carries how the change ended."""

    def __init__(self, outcome: Outcome) -> None:
        self.outcome = outcome


async def in_one_change(store: BindingStore, change: StepEffect) -> Outcome:
    """Commit all that `change` writes, or nothing where it is refused or cannot be done. An
    incomplete one is committed: it has written down what it leaves owed."""
    try:
        async with store.one_change():
            outcome = await change()
            if outcome.status not in (OutcomeStatus.COMPLETE, OutcomeStatus.INCOMPLETE):
                raise _UndoneError(outcome)
            return outcome
    except _UndoneError as undone:
        return undone.outcome


def _steps_for(op: Operation) -> tuple[str, ...]:
    return ("record",) if op.kind in ("delegate", "revoke_delegation") else ("record", "binding")


async def _step_done(store: BindingStore, record: OperationRecord, step: str) -> None:
    steps = dict(record.steps)
    steps[step] = "done"
    await store.update_operation(replace(
        record, state=OperationJournalState.INCOMPLETE, steps=MappingProxyType(steps),
        outcome="", detail="",
    ))
    object.__setattr__(record, "steps", MappingProxyType(steps))


async def _finish(
    store: BindingStore,
    record: OperationRecord,
    state: OperationJournalState,
    outcome: str,
    detail: str = "",
) -> None:
    await store.update_operation(replace(record, state=state, outcome=outcome, detail=detail))


async def close_recorded(store: BindingStore) -> None:
    """Close what an earlier release left open to be published: on record, it is in force."""
    for record in await store.incomplete_operations():
        if set(record.steps) == {"publish"}:
            await _finish(store, record, OperationJournalState.COMPLETE,
                          OutcomeStatus.COMPLETE.value)


def _pending(record: OperationRecord, step: str) -> bool:
    return record.steps.get(step) != "done"


def _unrecorded(record: OperationRecord) -> bool:
    return any(_pending(record, step) for step in record.steps)


async def _fail(
    store: BindingStore, record: OperationRecord, outcome: Outcome
) -> Outcome:
    """Report journaled partial writes and retain their unfinished effects."""
    await _finish(store, record, OperationJournalState.INCOMPLETE,
                  outcome.status.value, outcome.detail)
    if any(done == "done" for done in record.steps.values()):
        return incomplete(outcome.detail)
    return outcome


async def _journal_after_failure(
    store: BindingStore, op: Operation
) -> Outcome | None:
    """Read the exact recorded effect after failure, or retain uncertainty."""
    try:
        record = await store.operation(op.operation_id)
    except Exception:  # noqa: BLE001 — an unreadable journal is a clean outage
        return None
    if record is None:
        return None
    if record.kind != op.kind or record.snapshot != _op_snapshot(op):
        return denied("operation-conflict")
    if record.state is OperationJournalState.COMPLETE:
        return Outcome(OutcomeStatus(record.outcome or "complete"),
                       record.detail or "replayed")
    if any(done == "done" for done in record.steps.values()):
        return incomplete("store-failure")
    return None


async def _recorded_replay(store: BindingStore, op: Operation) -> Outcome | None:
    """A journaled op id replays its recorded state; a different effect conflicts."""
    recorded = await store.operation(op.operation_id)
    if recorded is None:
        return None
    if recorded.kind != op.kind or recorded.snapshot != _op_snapshot(op):
        return denied("operation-conflict")
    if recorded.state is OperationJournalState.COMPLETE:
        return Outcome(
            OutcomeStatus(recorded.outcome or "complete"),
            recorded.detail or "replayed")
    return incomplete("replayed: still incomplete")


async def _revisions_fresh(store: BindingStore, op: Operation) -> Outcome | None:
    """Revalidate the revisions the submitter observed, at commitment, before ANY effect."""
    for name, observed in op.observed_revisions.items():
        if name == "identity":
            person_id = op.target.person_id
            if (
                person_id is None
                and isinstance(op.payload, (AccessChange, Delegation))
                and isinstance(op.payload.subject, Identity)
            ):
                person_id = op.payload.subject.id
            if person_id is None:
                person_id = op.actor.person_id
            if person_id is None:
                continue
            person = await store.person(person_id)
            if person is None:
                return denied("unknown-person")
            if str(person.revision) != observed:
                return denied("stale-identity-revision")
        elif name == "ownership" and op.target.account is not None:
            record = await store.record_for(account=op.target.account)
            if record is not None and str(record.revision) != observed:
                return denied("stale-ownership-revision")
        # "authority": unversioned; it is read again where the change is decided.
    return None


def _digest_lines(lines: Iterable[str]) -> str:
    """One canonical digest over a fact set — order-free, exact."""
    return hashlib.sha256("\n".join(sorted(lines)).encode()).hexdigest()


def _effect_digest(snapshot: MappingProxyType[str, Any]) -> str:
    """The journaled effect's fingerprint — a same-instant replay must match it."""
    return hashlib.sha256(json.dumps(
        dict(snapshot), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


async def _scope_authority(
    statements: StatementRecord, topology: TopologySource, scope: Scope
) -> CheckResult | str:
    """The digest an `authority` observed-revision compares against for one scope."""
    try:
        address = await topology.address_of(scope)
    except Exception:  # noqa: BLE001 — broken topology is unavailable, never a digest
        return check_unavailable("topology-unavailable")
    if address is None:
        return check_unavailable("unknown-scope")
    try:
        held = await statements.all_statements()
    except Exception:  # noqa: BLE001 — broken record is unavailable, never a digest
        return check_unavailable("authority-unavailable")
    return _digest_lines("|".join(statement_row(s)) for s in held if s.resource == address)


async def _person_authority(
    store: BindingStore,
    statements: StatementRecord,
    persons: frozenset[str],
) -> CheckResult | str:
    """The digest an `authority` observed-revision compares against for a person set."""
    try:
        held = await statements.all_statements()
    except Exception:  # noqa: BLE001 — broken record is unavailable, never a digest
        return check_unavailable("authority-unavailable")
    lines = [
        "|".join(statement_row(statement))
        for statement in held
        if isinstance(statement.subject, Identity) and statement.subject.id in persons
    ]
    for person in persons:
        for membership in await store.memberships_for(person):
            lines.append(
                f"membership:{membership.scope.kind.value}:{membership.scope.id}:"
                f"{membership.state.value}:{','.join(sorted(membership.sources))}"
            )
    return _digest_lines(lines)


@dataclass(frozen=True)
class _ReplayOp:
    """Rebuild only the write effect. A fresh operation would readmit an actor already checked at
    commitment and could prevent replay."""

    operation_id: str
    kind: str
    person_id: str | None
    scope: Scope
    payload: object
    sync_source: str = "sync"
    service: str = ""


def _rebuild(record: OperationRecord) -> _ReplayOp | None:
    """Reconstruct the effect from the journal snapshot — `None` when it names no known kind."""
    snap = dict(record.snapshot)
    kind = snap.get("kind")
    if "target_scope" not in snap:
        return None
    try:
        scope = _scope_from(snap["target_scope"])
        payload: object
        if kind in ("grant_access", "revoke_access"):
            payload = AccessChange(
                effect=Effect(snap["effect"]),
                subject=_subject_from(snap["subject"]),
                actions=frozenset(Action(a) for a in snap["actions"]),
            )
        elif kind in ("delegate", "revoke_delegation"):
            payload = Delegation(
                subject=_subject_from(snap["subject"]),
                actions=frozenset(Action(a) for a in snap["actions"]),
                effect=Effect(snap.get("effect", Effect.ALLOW.value)),
            )
        elif kind == "sync_membership":
            payload = RosterSync(
                members=frozenset(
                    _ident_from(i) for i in snap.get("members", [])
                ),
                complete=bool(snap["complete"]),
                collection=snap.get("collection", ""),
                observed_ms=int(snap.get("observed_ms", 0)),
            )
        else:
            return None
        return _ReplayOp(
            operation_id=record.operation_id,
            kind=str(kind),
            person_id=snap.get("target_person"),
            scope=scope,
            payload=payload,
            sync_source=snap.get("sync_source", "sync"),
            service=str(snap.get("service") or ""),
        )
    except (KeyError, ValueError, TypeError):
        return None
