"""Bind bilateral approval to observed ownership and revisions. Under the gate revalidate, journal,
hold, begin commit, consolidate bindings and statements, retire the old identity and sessions,
publish and verify. Release only owned holds before marking committed. Incomplete steps keep
access unavailable until replay proves agreement."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import Any

from nora.domain.access_contract import MANAGEMENT_ACTIONS, Effect, Identity
from nora.domain.account_linking import (
    LinkObservation,
    LinkState,
    LinkStateError,
    PendingLink,
)
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    CheckResult,
    ManagedAccount,
    ManagedError,
    OperationConflictError,
    OperationJournalState,
    OperationRecord,
    Outcome,
    OutcomeStatus,
    PersonLifecycle,
    Verdict,
    check_denied,
    check_unavailable,
    complete,
    denied,
    unavailable,
)
from nora.domain.managed_ports import (
    BindingStore,
    IdentityRegistry,
    LinkRequestStore,
)
from nora.domain.management import LinkSide, Scope, ScopeKind
from nora.people.app.managed_authority import AuthorityService
from nora.people.app.managed_ops import (
    _finish,
    _ident_from,
    _ident_snapshot,
    _pending,
    _person_authority,
    _step_done,
    bound_records,
    end_every_sign_in,
)
from nora.people.app.unlinked_proofs import UnlinkedProofs
from nora.people.domain.statement_record import StatementRecord

log = logging.getLogger("nora.people.managed")

_PUBLISH_KIND = "publish_link"
_PUBLISH_STEPS = ("consolidate", "kratos", "publish", "readback")
_UNLINK_KIND = "unlink_account"
#: How far back an approved request is looked for that nobody began to carry out.
_TAKEN_UP_WITHIN = timedelta(hours=1)
_OWNERSHIP_KINDS = frozenset({_PUBLISH_KIND, _UNLINK_KIND})


def _journal_id(request_id: str) -> str:
    return f"publish-link:{request_id}"


def _scope_key(scope: Scope) -> str:
    return f"{scope.kind.value}:{scope.id}"


@dataclass(frozen=True)
class _CommitPlan:
    """The live reads a commit revalidates and the journaled effect it
    records — computed once, inside the mutation gate."""
    owners: Mapping[Identifier, str]
    active_people: frozenset[str]
    revisions: Mapping[str, str]
    survivor: str
    loser: str
    loser_kratos: str | None
    loser_supports: Mapping[Scope, frozenset[str]]
    kept: frozenset[str]
    brought: frozenset[str]


class LinkPublicationService:
    """The request/approval boundary's other half: observation, commit and
    restart reconciliation over the durable `PendingLink` rows the
    `LinkRequestStore` recorded."""

    def __init__(
        self,
        bindings: BindingStore,
        statements: StatementRecord,
        authority: AuthorityService,
        registry: IdentityRegistry,
        links: LinkRequestStore,
        proofs: UnlinkedProofs | None = None,
    ) -> None:
        self._proofs = proofs
        self._bindings = bindings
        self._statements = statements
        self._authority = authority
        self._registry = registry
        self._links = links

    async def managers(self, persons: frozenset[str]) -> frozenset[str]:
        """Those of `persons` who hold a management action anywhere; raises when the record
        cannot be read."""
        return persons & await self.every_manager()

    async def every_manager(self) -> frozenset[str]:
        """Everybody who holds a management action anywhere; raises when unread."""
        return frozenset(
            s.subject.id for s in await self._statements.all_statements()
            if isinstance(s.subject, Identity)
            and s.effect is Effect.ALLOW and s.action in MANAGEMENT_ACTIONS)

    async def first_survivor(self, persons: frozenset[str]) -> str:
        """Whose identity stays: who manages access where only one does, else who was
        registered first."""
        managers = await self.managers(persons)
        since: dict[str, datetime] = {}
        for person_id in managers or persons:
            person = await self._bindings.person(person_id)
            if person is None or person.registered_at is None:
                raise LookupError("an identity's registration time cannot be read")
            since[person_id] = person.registered_at
        return min(since, key=lambda person_id: (since[person_id], person_id))

    async def observe(
        self, *, initiating: Identifier, receiving: Identifier,
        surviving_person: str | None = None,
    ) -> LinkObservation | CheckResult:
        """Capture both current owners, whose identity stays, and the live revisions that
        approval binds. Refuse a proposed `surviving_person` that is not the one who stays."""
        try:
            return await self._observe(initiating, receiving, surviving_person)
        except Exception:
            log.exception("link observation failed")
            return check_unavailable("store-failure")

    async def _observe(
        self, initiating: Identifier, receiving: Identifier,
        proposed: str | None,
    ) -> LinkObservation | CheckResult:
        bound = await self._bound({
            LinkSide.INITIATING: initiating, LinkSide.RECEIVING: receiving,
        })
        if isinstance(bound, CheckResult):
            return bound
        owners = {side: record.person_id for side, record in bound.items()}
        if owners[LinkSide.INITIATING] == owners[LinkSide.RECEIVING]:
            return check_denied("already-linked")
        if proposed is not None and proposed not in owners.values():
            return check_denied("survivor-not-owner")
        people = await self._people(
            frozenset(owners.values()),
            require_identity=frozenset(owners.values()),
        )
        if isinstance(people, CheckResult):
            return people
        survivor = await self.first_survivor(frozenset(owners.values()))
        if proposed not in (None, survivor):
            return check_denied("link-refused")  # not why: who came first is not theirs to know
        ends = next(side for side in LinkSide if owners[side] != survivor)
        if await self._brought_in(bound[ends]):
            # Only the asking side is told so, and only of its own account.
            return check_denied(
                "account-brought-in" if ends is LinkSide.INITIATING else "link-refused")
        revisions = await self._link_revisions(bound, people)
        if isinstance(revisions, CheckResult):
            return revisions
        return LinkObservation(
            owners=owners,
            receiving_person=owners[LinkSide.RECEIVING],
            surviving_person=survivor,
            revisions=revisions,
        )

    async def _brought_in(self, account: ManagedAccount) -> bool:
        """Whether an account its identity held before a link that brought it in is still there."""
        links = await self._links.that_brought((account.account_id,))
        held = {a.account_id for a in await self._bindings.bound_accounts((account.person_id,))}
        return any(link.kept & held for link in links)

    async def _bound(
        self, accounts: Mapping[LinkSide, Identifier]
    ) -> dict[LinkSide, Any] | CheckResult:
        """Each account's live BOUND record — exact or refused."""
        out: dict[LinkSide, Any] = {}
        for side, ident in accounts.items():
            record = await self._bindings.record_for(account=ident)
            if record is None or record.state is not AccountState.BOUND:
                return check_denied("account-unbound")
            out[side] = record
        return out

    async def _people(
        self, persons: frozenset[str], *, require_identity: frozenset[str]
    ) -> dict[str, Any] | CheckResult:
        """Live person records: present, ACTIVE, unheld and Kratos-verified."""
        out: dict[str, Any] = {}
        for person_id in persons:
            person = await self._bindings.person(person_id)
            if person is None:
                return check_denied("absent-person")
            if person.lifecycle is not PersonLifecycle.ACTIVE:
                return check_denied("person-suspended")
            if await self._bindings.identity_held(person_id) is not False:
                return check_unavailable("identity-publication-pending")
            state = await self._registry.identity_state(external_id=person_id)
            if state.verdict is Verdict.DENIED:
                return check_denied("identity-inactive")
            if state.verdict is Verdict.UNAVAILABLE:
                return check_unavailable("identity-unavailable")
            if person_id in require_identity and state.verdict is not Verdict.ALLOWED:
                return check_unavailable("identity-unconfirmed")
            out[person_id] = person
        return out

    async def _link_revisions(
        self, bound: Mapping[LinkSide, Any], people: Mapping[str, Any]
    ) -> Mapping[str, str] | CheckResult:
        """The revision set a request records — shared by observe and commit."""
        authority = await _person_authority(
            self._bindings, self._statements, frozenset(people)
        )
        if isinstance(authority, CheckResult):
            return authority
        sides = (LinkSide.INITIATING, LinkSide.RECEIVING)
        return MappingProxyType({
            "identity": ":".join(
                str(people[person].revision) for person in sorted(people)
            ),
            "ownership": ":".join(
                f"{bound[side].revision}@{bound[side].person_id}" for side in sides
            ),
            "authority": authority,
        })

    async def authority_revision(self, person_id: str) -> str | None:
        """The live `authority` digest a holder's observed revisions bind —
        `None` when any store cannot answer (never a guessed value)."""
        result = await _person_authority(
            self._bindings, self._statements, frozenset({person_id})
        )
        return result if isinstance(result, str) else None

    async def commit(self, request_id: str, *, now: datetime) -> Outcome:
        """Publish one fully-approved request — account-exact and effect-
        bound by the stored `PendingLink`; the journal id is derived from
        the request so a retry or a restart resumes rather than re-asks."""
        try:
            async with self._bindings.mutation():
                return await self._commit(request_id, now)
        except OperationConflictError:
            return denied("operation-conflict")
        except ManagedError:
            raise
        except Exception:
            log.exception("link publication failed")
            return unavailable("store-failure")

    async def _commit(self, request_id: str, now: datetime) -> Outcome:
        link = await self._links.get(request_id)
        if link is None:
            return denied("unknown-request")
        record = await self._bindings.operation(_journal_id(request_id))
        if link.state is LinkState.COMMITTED:
            return await self._finish_committed(record)
        if link.state is LinkState.COMMITTING:
            if record is None:
                return unavailable("journal-missing")
            return await self._resume_committed(record, link)
        if link.state is not LinkState.PENDING:
            if record is not None and record.state is not OperationJournalState.COMPLETE:
                released = await self._release_holds(record)
                if released.status is not OutcomeStatus.COMPLETE:
                    return released
                await _finish(self._bindings, record, OperationJournalState.COMPLETE,
                              "denied", f"request-{link.state.value}")
            return denied(f"request-{link.state.value}")
        if not link.ready:
            return denied("awaiting-approvals")
        return await self._refused_for_good(link, now, await self._carry_out(link, record, now))

    async def _refused_for_good(
        self, link: PendingLink, now: datetime, outcome: Outcome,
    ) -> Outcome:
        """Close a request whose approvals can never be carried out; one that lapsed says so."""
        if outcome.status is OutcomeStatus.DENIED and link.expire(now).ready:
            await self._links.close(link.request_id)
        return outcome

    async def _carry_out(
        self, link: PendingLink, record: OperationRecord | None, now: datetime,
    ) -> Outcome:
        if record is not None and record.state is not OperationJournalState.COMPLETE:
            released = await self._release_holds(record)
            if released.status is not OutcomeStatus.COMPLETE:
                return released
        plan = await self._plan(link)
        if isinstance(plan, Outcome):
            if (plan.status is OutcomeStatus.DENIED and record is not None
                    and record.state is not OperationJournalState.COMPLETE):
                await _finish(self._bindings, record,
                              OperationJournalState.COMPLETE,
                              plan.status.value, plan.detail)
            return plan
        if record is not None and record.state is OperationJournalState.COMPLETE:
            return Outcome(OutcomeStatus(record.outcome or "complete"), record.detail)
        if record is None:
            recorded = await self._record_publish(link, plan)
            if isinstance(recorded, Outcome):
                return recorded
            record = recorded
        elif dict(record.snapshot) != self._snapshot(link, plan):
            await _finish(self._bindings, record, OperationJournalState.COMPLETE,
                          "denied", "effect-conflict")
            return denied("effect-conflict")
        return await self._publish(record, link, plan, now)

    async def _publish(
        self, record: OperationRecord, link: PendingLink,
        plan: _CommitPlan, now: datetime,
    ) -> Outcome:
        """Holds first, then the COMMITTING transition, then the journaled steps."""
        for person in (plan.survivor, plan.loser):
            outcome = await self._bindings.hold_identity(
                person_id=person, operation_id=record.operation_id
            )
            if outcome.status is not OutcomeStatus.COMPLETE:
                return outcome
        try:
            await self._links.begin_commit(
                link.request_id, owners=plan.owners,
                active_people=plan.active_people,
                revisions=plan.revisions, now=now, kept=plan.kept, brought=plan.brought)
        except LinkStateError as error:
            released = await self._release_holds(record)
            if released.status is not OutcomeStatus.COMPLETE:
                return released
            await _finish(self._bindings, record, OperationJournalState.COMPLETE,
                          "denied", str(error))
            return denied(str(error))
        return await self._run_steps(record)

    async def _resume_committed(
        self, record: OperationRecord, link: PendingLink
    ) -> Outcome:
        """COMMITTING: re-place this operation's holds and resume its recorded steps."""
        snapshot = dict(record.snapshot)
        for person in (snapshot["survivor"], snapshot["loser"]):
            outcome = await self._bindings.hold_identity(
                person_id=person, operation_id=record.operation_id
            )
            if outcome.status is not OutcomeStatus.COMPLETE:
                return outcome
        return await self._run_steps(record, link=link)

    async def _finish_committed(self, record: OperationRecord | None) -> Outcome:
        """COMMITTED: release this operation's holds and close the journal."""
        if record is None:
            return unavailable("journal-missing")
        if record.state is OperationJournalState.COMPLETE:
            return Outcome(
                OutcomeStatus(record.outcome or "complete"), record.detail)
        released = await self._release_holds(record)
        if released.status is not OutcomeStatus.COMPLETE:
            return released
        await _finish(self._bindings, record, OperationJournalState.COMPLETE,
                      "complete")
        return complete()

    async def _plan(self, link: PendingLink) -> _CommitPlan | Outcome:
        """The live revalidation plus the exact Keto fact set to normalize."""
        bound = await self._bound({
            side: link.pair.account(side) for side in LinkSide
        })
        if isinstance(bound, CheckResult):
            return denied(bound.detail)
        owners = {
            link.pair.account(side): bound[side].person_id for side in LinkSide
        }
        person_ids = frozenset(owners.values())
        if len(person_ids) != 2 or link.surviving_person not in person_ids:
            return denied("survivor-not-owner")
        people = await self._people(
            person_ids, require_identity=person_ids,
        )
        if isinstance(people, CheckResult):
            if people.verdict is Verdict.UNAVAILABLE:
                return unavailable(people.detail)
            return denied(people.detail)
        if link.surviving_person != await self.first_survivor(person_ids):
            return denied("survivor-changed")
        revisions = await self._link_revisions(bound, people)
        if isinstance(revisions, CheckResult):
            return unavailable(revisions.detail)
        loser = next(p for p in person_ids if p != link.surviving_person)
        supports = {
            m.scope: frozenset(m.sources)
            for m in await self._bindings.memberships_for(loser)
            if m.sources
        }
        return _CommitPlan(
            owners=MappingProxyType(owners),
            active_people=person_ids,
            revisions=MappingProxyType(revisions),
            survivor=link.surviving_person,
            loser=loser,
            loser_kratos=people[loser].kratos_identity_id,
            loser_supports=MappingProxyType(supports),
            kept=frozenset(await bound_records(self._bindings, link.surviving_person)),
            brought=frozenset(await bound_records(self._bindings, loser)),
        )

    def _snapshot(self, link: PendingLink, plan: _CommitPlan) -> dict[str, Any]:
        """The journaled effect — the recorded step set a restart replays."""
        return {
            "request_id": link.request_id,
            "survivor": plan.survivor,
            "loser": plan.loser,
            "loser_kratos": plan.loser_kratos,
            "pair": {
                side.value: _ident_snapshot(link.pair.account(side))
                for side in LinkSide
            },
            "supports": {
                _scope_key(scope): sorted(sources)
                for scope, sources in plan.loser_supports.items()
            },
        }

    async def _record_publish(
        self, link: PendingLink, plan: _CommitPlan
    ) -> OperationRecord | Outcome:
        record = OperationRecord(
            operation_id=_journal_id(link.request_id),
            kind=_PUBLISH_KIND,
            state=OperationJournalState.PENDING,
            steps=MappingProxyType(dict.fromkeys(_PUBLISH_STEPS, "pending")),
            snapshot=MappingProxyType(self._snapshot(link, plan)),
        )
        outcome = await self._bindings.record_operation(record)
        return record if outcome.status is OutcomeStatus.COMPLETE else outcome

    async def _run_steps(
        self, record: OperationRecord, link: PendingLink | None = None
    ) -> Outcome:
        snapshot = dict(record.snapshot)
        outcome = await self._step(
            record, "consolidate",
            lambda: self._consolidate(snapshot),
        )
        if outcome.status is OutcomeStatus.COMPLETE:
            outcome = await self._step(
                record, "kratos", lambda: self._retire_kratos(snapshot))
        if outcome.status is OutcomeStatus.COMPLETE:
            outcome = await self._step(
                record, "publish", self._authority._publish)
        if outcome.status is OutcomeStatus.COMPLETE:
            outcome = await self._step(
                record, "readback", lambda: self._readback(snapshot))
        if outcome.status is not OutcomeStatus.COMPLETE:
            await _finish(self._bindings, record, OperationJournalState.INCOMPLETE,
                          outcome.status.value, outcome.detail)
            return outcome
        return await self._tail(record, link)

    async def _consolidate(self, snapshot: Mapping[str, Any]) -> Outcome:
        survivor, loser = snapshot["survivor"], snapshot["loser"]
        outcome = await self._bindings.consolidate(survivor=survivor, former=loser)
        if outcome.status is not OutcomeStatus.COMPLETE:
            return outcome
        held = [s for s in await self._statements.all_statements() if s.subject == Identity(loser)]
        return await self._statements.change(
            add=[replace(s, subject=Identity(survivor)) for s in held], release=held,
            operation_id=_journal_id(snapshot["request_id"]))

    async def _step(
        self, record: OperationRecord, step: str, effect: Any
    ) -> Outcome:
        if not _pending(record, step):
            return complete()
        outcome = await effect()
        if outcome.status is OutcomeStatus.COMPLETE:
            await _step_done(self._bindings, record, step)
        return outcome

    async def _retire_kratos(self, snapshot: Mapping[str, Any]) -> Outcome:
        """Deactivate the retired person's identity and end its sessions."""
        loser = snapshot["loser"]
        outcome = await self._registry.set_state(external_id=loser, active=False)
        if outcome.status is not OutcomeStatus.COMPLETE:
            return outcome
        return await self._registry.drop_sessions(external_id=loser)

    async def _readback(self, snapshot: Mapping[str, Any]) -> Outcome:
        """Fail-closed agreement across bindings, statement record, supports and Kratos."""
        survivor = snapshot["survivor"]
        loser = snapshot["loser"]
        canonical = await self._bindings.canonical_person(loser)
        if canonical != survivor:
            return unavailable("read-back-mismatch")
        loser_subject = Identity(loser)
        if any(s.subject == loser_subject for s in await self._statements.all_statements()):
            return unavailable("read-back-mismatch")
        for side in ("initiating", "receiving"):
            ident = _ident_from(snapshot["pair"][side])
            bound = await self._bindings.record_for(account=ident)
            if bound is None or bound.person_id != survivor:
                return unavailable("read-back-mismatch")
        survivor_members = {
            m.scope: frozenset(m.sources)
            for m in await self._bindings.memberships_for(survivor)
        }
        for key, sources in snapshot["supports"].items():
            kind, _, scope_id = key.partition(":")
            scope = Scope(kind=ScopeKind(kind), id=scope_id)
            if not set(sources) <= set(survivor_members.get(scope, ())):
                return unavailable("read-back-mismatch")
        state = await self._registry.identity_state(external_id=loser)
        if state.verdict in {Verdict.UNAVAILABLE, Verdict.UNKNOWN_SCOPE}:
            return unavailable("identity-unavailable")
        if state.verdict is Verdict.ALLOWED:
            return unavailable("kratos-not-retired")
        return complete()

    async def _tail(
        self, record: OperationRecord, link: PendingLink | None
    ) -> Outcome:
        """Release ONLY this operation's holds, mark COMMITTED, close the journal."""
        snapshot = dict(record.snapshot)
        request_id = snapshot["request_id"]
        if link is None:
            link = await self._links.get(request_id)
        if link is None or link.state not in {LinkState.COMMITTING, LinkState.COMMITTED}:
            return unavailable("request-state-unconfirmed")
        if link.state is LinkState.COMMITTING:
            await self._links.mark_committed(request_id)
        released = await self._release_holds(record)
        if released.status is not OutcomeStatus.COMPLETE:
            return released
        await _finish(self._bindings, record, OperationJournalState.COMPLETE,
                      "complete")
        return complete()

    async def reconcile(self) -> tuple[OperationRecord, ...]:
        """Resume only recorded publish and unlink steps. Session and authority journals have
        separate owners. The last step of an unlink is taken outside the lock."""
        async with self._bindings.mutation():
            finished = await self._reconcile()
        return finished if self._proofs is None else (
            *finished, *await self._proofs.finish_left())

    async def _reconcile(self) -> tuple[OperationRecord, ...]:
        finished: list[OperationRecord] = []
        for record in await self._bindings.incomplete_operations():
            if record.kind not in _OWNERSHIP_KINDS:
                continue
            try:
                if record.kind == _PUBLISH_KIND:
                    outcome = await self._resume_publish(record)
                else:
                    outcome = await self._resume_unlink(record)
            except ManagedError:
                raise
            except Exception:
                log.exception("ownership replay failed")
                outcome = unavailable("store-failure")
            if outcome.status is OutcomeStatus.COMPLETE:
                current = await self._bindings.operation(record.operation_id)
                if (current is not None
                        and current.state is OperationJournalState.COMPLETE):
                    finished.append(current)
        await self._take_up_approved()
        return tuple(finished)

    async def _take_up_approved(self) -> None:
        """Carry out what both holders approved when the stores could not be reached then."""
        now = _utcnow()
        for link in await self._links.opened_since(now - _TAKEN_UP_WITHIN):
            if link.expire(now).ready:
                try:
                    await self._commit(link.request_id, now)
                except Exception as error:  # noqa: BLE001 — the next pass takes it up again
                    log.error("approved link not carried out (%s)", type(error).__name__)

    async def _resume_publish(self, record: OperationRecord) -> Outcome:
        snapshot = dict(record.snapshot)
        link = await self._links.get(snapshot["request_id"])
        if link is None:
            return unavailable("request-state-unconfirmed")
        if link.state is LinkState.COMMITTED:
            return await self._finish_committed(record)
        if link.state is LinkState.COMMITTING:
            return await self._resume_committed(record, link)
        released = await self._release_holds(record)
        if released.status is not OutcomeStatus.COMPLETE:
            return released
        if link.state is not LinkState.PENDING:
            await _finish(self._bindings, record, OperationJournalState.COMPLETE,
                          "denied", f"request-{link.state.value}")
            return denied(f"request-{link.state.value}")
        now = _utcnow()
        return await self._refused_for_good(link, now, await self._begin_again(record, link, now))

    async def _begin_again(
        self, record: OperationRecord, link: PendingLink, now: datetime,
    ) -> Outcome:
        # PENDING with a journal: the commit attempt died before the
        # transition — rebuild the plan; drift in the recorded effect
        # refuses instead of silently publishing a different one.
        plan = await self._plan(link)
        if isinstance(plan, Outcome):
            if plan.status is OutcomeStatus.DENIED:
                await _finish(self._bindings, record, OperationJournalState.COMPLETE,
                              plan.status.value, plan.detail)
            return plan
        if dict(record.snapshot) != self._snapshot(link, plan):
            await _finish(self._bindings, record, OperationJournalState.COMPLETE,
                          "denied", "effect-conflict")
            return denied("effect-conflict")
        return await self._publish(record, link, plan, now)

    async def _resume_unlink(self, record: OperationRecord) -> Outcome:
        """Replay binding, sessions and the read-back; proofs are left to `finish_left`."""
        snapshot = dict(record.snapshot)
        ident = _ident_from(snapshot["account"])
        person = await self._bindings.canonical_person(
            snapshot["expected_person"]) or snapshot["expected_person"]
        outcome = await self._step(record, "binding", lambda: self._revoke(ident))
        if outcome.status is OutcomeStatus.COMPLETE:
            outcome = await self._step(
                record, "sessions", lambda: self._sessions_dropped(person))
        if outcome.status is OutcomeStatus.COMPLETE:
            outcome = await self._step(
                record, "readback",
                lambda: self._binding_absent(ident))
        if outcome.status is not OutcomeStatus.COMPLETE:
            await _finish(self._bindings, record, OperationJournalState.INCOMPLETE,
                          outcome.status.value, outcome.detail)
        return outcome

    async def _sessions_dropped(self, person_id: str) -> Outcome:
        """Require the registry's positive session-revocation read-back."""
        return await end_every_sign_in(self._bindings, self._registry, person_id)

    async def _release_holds(self, record: OperationRecord) -> Outcome:
        """Clear only this operation's holds at a safe preparation or completed-effect boundary."""
        for person in (record.snapshot["survivor"], record.snapshot["loser"]):
            outcome = await self._bindings.release_identity_hold(
                person_id=person, operation_id=record.operation_id)
            if outcome.status is not OutcomeStatus.COMPLETE:
                return outcome
        return complete()

    async def _revoke(self, ident: Identifier) -> Outcome:
        bound = await self._bindings.account_for(
            ident.platform, ident.kind, ident.value)
        if bound is None:
            return complete()
        return await self._bindings.revoke_binding(account=ident)

    async def _binding_absent(self, ident: Identifier) -> Outcome:
        bound = await self._bindings.account_for(
            ident.platform, ident.kind, ident.value)
        return complete() if bound is None else unavailable("read-back-mismatch")


def _utcnow() -> datetime:
    return datetime.now(UTC)
