"""Journal intent, revalidate live delegation, binding and containment at commitment, then apply and
verify before completion. Operation construction checks shape and actor kind only. Failed
revocation blocks stale grants by person and scope. Idempotent pending steps replay from
committed intent without a fresh actor."""


from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from typing import cast
from uuid import uuid4

from nora.access import IdentityAccess
from nora.domain.access_contract import Action, Identity, Question
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    IdentifierConflictError,
    ManagedAccount,
    ManagedError,
    ManagedMembership,
    ManagedPerson,
    MembershipState,
    ObservationFreshness,
    OperationConflictError,
    OperationJournalState,
    OperationRecord,
    Outcome,
    OutcomeStatus,
    PersonLifecycle,
    Verdict,
    complete,
    denied,
    unavailable,
)
from nora.domain.managed_ports import (
    BindingStore,
    IdentityRegistry,
    LinkRequestStore,
    TopologySource,
)
from nora.domain.management import (
    AccountObservation,
    AccountRegistration,
    Operation,
    Unlink,
)
from nora.domain.presence_circles import CircleObservations, CircleRecord
from nora.domain.resource_registry import INSTANCE
from nora.people.app.client_sign_in_cleanup import ClientSignInCleanup
from nora.people.app.link_publication import LinkPublicationService
from nora.people.app.managed_authority import AuthorityService
from nora.people.app.managed_ops import (
    StepEffect,
    _fail,
    _finish,
    _journal_after_failure,
    _op_snapshot,
    _pending,
    _publication_refusal,
    _record,
    _recorded_replay,
    _revisions_fresh,
    _step_done,
    end_every_sign_in,
)
from nora.people.app.managed_profile import (
    ProfileService,
    ScopedProfileService,
)
from nora.people.app.presence_identity import ManagedPresenceAccounts
from nora.people.app.registry_inside import SignsFromInside
from nora.people.app.registry_steps import RegistryChanges
from nora.people.app.unlinked_proofs import UNLINK_STEPS, UnlinkedProofs
from nora.people.domain.grant_store import GrantStore
from nora.people.domain.member_lists import MemberListReads
from nora.people.domain.proofs import ProofAuthority
from nora.people.domain.statement_record import StatementRecord

log = logging.getLogger("nora.people.managed")

_REFUSED = "operation not wired in this slice"

class ManagedServices:
    """The assembled managed-backend graph — what `nora.people.wire` hands
    composition and what tests assemble directly."""

    def __init__(
        self,
        bindings: BindingStore,
        statements: StatementRecord,
        grants: GrantStore,
        topology: TopologySource,
        registry: IdentityRegistry,
        links: LinkRequestStore,
        freshness: ObservationFreshness | None = None,
        *,
        access: IdentityAccess | None = None,
        circle_observations: CircleObservations | None = None,
        record_circles: CircleRecord | None = None,
        proofs: ProofAuthority | None = None,
        client_sign_ins: ClientSignInCleanup | None = None,
        member_lists: MemberListReads | None = None,
        tool_servers: Mapping[str, str] | None = None,
    ) -> None:
        self.bindings = bindings
        self._client_sign_ins = client_sign_ins
        self.statements = statements
        self.grants = grants
        self.topology = topology
        self.registry = registry
        self.links = links
        self.freshness = freshness or ObservationFreshness()
        self.proofs = proofs
        unlinked = None if proofs is None else UnlinkedProofs(bindings, statements, proofs)
        self.registration = RegistrationService(bindings, registry, unlinked, topology)
        self.authority = AuthorityService(
            bindings, statements, grants, topology, self.freshness
        )
        self.registry_changes = RegistryChanges(
            bindings, statements, topology, self.authority, member_lists, tool_servers or {})
        self.signs_from_inside = SignsFromInside(self.registry_changes, registry)
        self.publication = LinkPublicationService(
            bindings, statements, self.authority, registry, links, unlinked,
        )
        self.profile = ProfileService(bindings, registry, self.publication)
        self.scoped_profile = ScopedProfileService(bindings, self.authority)
        # Consumer reads use these same authorities; managed reads never fall back to files.
        self.access = access or IdentityAccess(
            bindings=bindings, authority=self.authority, topology=topology,
            registry=registry, presence_accounts=ManagedPresenceAccounts(
                bindings, registry, circle_observations, record_circles),
        )

    async def grants_reachable(self) -> bool:
        """Whether the grant store can answer: one real question, whatever the verdict."""
        registry = await self.topology.registry()
        question = Question(
            Identity("boot-probe"), False, Action.MANAGE_MEMBERS, INSTANCE)
        answer, = await self.grants.ask((question,), registry)
        return answer.verdict is not Verdict.UNAVAILABLE

    async def reconcile(self) -> tuple[OperationRecord, ...]:
        """Resume each journal owner independently; an outage leaves its holds intact."""
        finished: list[OperationRecord] = []
        # The authority publishes, which brings in force every change of the registry as well.
        for service in (self.publication, self.authority, self.profile, self.scoped_profile,
                        self.signs_from_inside,
                        *((self._client_sign_ins,) if self._client_sign_ins else ())):
            try:
                finished.extend(await service.reconcile())
            except ManagedError:
                raise
            except Exception as error:  # noqa: BLE001 — other journal owners still recover
                log.error("managed recovery unavailable (%s)", type(error).__name__)
        return tuple(finished)

    async def run_reconciliation(self, *, interval_seconds: float) -> None:
        """Recover immediately at startup and retry while the runtime owns the task."""
        while True:
            await self.reconcile()
            await asyncio.sleep(interval_seconds)

    async def aclose(self) -> None:
        await self.bindings.aclose()
        await self.registry.aclose()
        await self.links.aclose()


class RegistrationService:
    """Discovery, registration, lifecycle and unlink — the binding-half
    operations (`identity.md`)."""

    def __init__(
        self, bindings: BindingStore, registry: IdentityRegistry,
        proofs: UnlinkedProofs | None = None, topology: TopologySource | None = None,
    ) -> None:
        self._bindings = bindings
        self._registry = registry
        self._proofs = proofs
        self._topology = topology

    async def apply(self, op: Operation) -> Outcome:
        try:
            async with self._bindings.mutation():
                outcome = await self._apply(op)
            return await self._proofs_taken(op, outcome)
        except IdentifierConflictError:
            # A concurrent claim landed between the pre-flight read and the
            # write — the store's unique ownership is the authority, and a
            # conflict is a denial, not a failure.
            return denied("identifier-conflict")
        except OperationConflictError:
            # Two first-commitments raced one operation_id and the journal
            # recorded the other effect.
            return denied("operation-conflict")
        except ManagedError:
            raise  # a violated invariant is a bug, not an outage
        except Exception:
            log.exception("binding store failed")
            # A store exception mid-run is not automatically a clean
            # outage — the journal, not the exception, says whether part
            # of the recorded effect already committed.
            admitted = await _journal_after_failure(self._bindings, op)
            return admitted if admitted is not None else unavailable("store-failure")

    async def _apply(self, op: Operation) -> Outcome:
        if op.kind != "suspend_identity":
            refusal = await _publication_refusal(self._bindings,
                people=(op.actor.person_id, op.target.person_id), payload=op.payload,
                account=op.target.account, scope=op.target.scope)
            if refusal is not None:
                return refusal
        if op.kind == "register_account":
            replay = await self._completed_registration(op)
            if replay is not None:
                return replay
            # Whoever asks looked before the lock was theirs; the place may be gone since.
            if self._topology is not None and not await self._topology.scope_exists(
                    cast(AccountRegistration, op.payload).scope):
                return denied("unknown-scope")
            resumed = await self._resume_registration(op)
            if resumed is not None:
                return resumed
        stale = await _revisions_fresh(self._bindings, op)
        if stale is not None:
            return stale
        if op.kind == "observe_account":
            recorded = await self._bindings.operation(op.operation_id)
            if (recorded is not None and recorded.kind == op.kind
                    and recorded.snapshot == _op_snapshot(op)
                    and recorded.state is not OperationJournalState.COMPLETE):
                return await self._observe(op)
        replay = await _recorded_replay(self._bindings, op)
        if replay is not None:
            return replay
        handler = {
            "observe_account": self._observe,
            "register_account": self._register,
            "suspend_identity": self._suspend,
            "reinstate_identity": self._reinstate,
            "unlink_account": self._unlink,
        }.get(op.kind)
        if handler is None:
            return denied(_REFUSED)
        return await handler(op)

    async def _completed_registration(self, op: Operation) -> Outcome | None:
        """A completed registration's retry re-reads its result; changed bindings still refuse."""
        recorded = await self._bindings.operation(op.operation_id)
        if recorded is None or recorded.state is not OperationJournalState.COMPLETE:
            return None
        if recorded.kind != op.kind or recorded.snapshot != _op_snapshot(op):
            return denied("operation-conflict")
        payload = cast(AccountRegistration, op.payload)
        account = op.target.account
        if account is None:
            return denied("missing-account")
        binding = await self._bindings.account_for(account.platform, account.kind, account.value)
        expected = await self._bindings.canonical_person(payload.person_id)
        if (binding is None or expected is None or binding.person_id != expected
                or binding.identifiers != payload.identifiers):
            return denied("registration-binding-changed")
        if await self._bindings.person_lifecycle(expected) is not PersonLifecycle.ACTIVE:
            return denied("person-suspended")
        return complete("replayed")

    async def _resume_registration(self, op: Operation) -> Outcome | None:
        """Resume only the still-owned effect recorded by this unfinished registration."""
        recorded = await self._bindings.operation(op.operation_id)
        if recorded is None or recorded.state is OperationJournalState.COMPLETE:
            return None
        if recorded.kind != op.kind or recorded.snapshot != _op_snapshot(op):
            return denied("operation-conflict")
        payload = cast(AccountRegistration, op.payload)
        bound = await self._already_owned(payload)
        person = await self._bindings.person(payload.person_id)
        if person is not None or not _pending(recorded, "binding"):
            if (person is None or bound is None
                    or bound.identifiers != payload.identifiers):
                return denied("registration-binding-changed")
            if person.lifecycle is not PersonLifecycle.ACTIVE:
                return denied("person-suspended")
        person = person or ManagedPerson(person_id=payload.person_id,
                                         lifecycle=PersonLifecycle.ACTIVE)
        account = bound or ManagedAccount(
            account_id=str(uuid4()),
            person_id=payload.person_id,
            platform=next(iter(payload.identifiers)).platform,
            identifiers=payload.identifiers,
            state=AccountState.BOUND,
        )
        membership = ManagedMembership(
            person_id=payload.person_id,
            scope=payload.scope,
            state=MembershipState.MEMBER,
            source="registration",
        )
        return await self._run_registration(
            recorded, person=person, membership=membership,
            binding=lambda: self._bindings.register(
                person=person, account=account, membership=membership),
        )

    async def _observe(self, op: Operation) -> Outcome:
        payload = cast(AccountObservation, op.payload)
        recorded = await self._bindings.operation(op.operation_id)
        resuming = recorded is not None and (
            recorded.state is not OperationJournalState.COMPLETE
        )
        # Every identifier must name one exact account; joining accounts requires bilateral linking.
        resolved: dict[str, ManagedAccount] = {}
        for ident in payload.identifiers:
            record = await self._bindings.record_for(account=ident)
            if record is not None:
                resolved[record.account_id] = record
        if len(resolved) > 1:
            return denied("observation-accounts-conflict")
        bound = next(iter(resolved.values()), None)
        if bound is None:
            person_id = f"person_{uuid4().hex[:20]}"
            account = ManagedAccount(
                account_id=str(uuid4()),
                person_id=person_id,
                platform=next(iter(payload.identifiers)).platform,
                identifiers=payload.identifiers,
                state=AccountState.BOUND,
            )
            person = ManagedPerson(
                person_id=person_id, lifecycle=PersonLifecycle.ACTIVE
            )
            return await self._register_effects(
                op, ("binding", "kratos", "correlation"),
                person=person, membership=None,
                binding=lambda: self._bindings.register(
                    person=person, account=account, membership=None
                ),
            )
        if not resuming and payload.identifiers <= bound.identifiers:
            # The group already names this one account — a replayed
            # observation widens nothing.
            return complete("already-observed")
        owner = await self._bindings.person(bound.person_id)
        if owner is None or owner.lifecycle is not PersonLifecycle.ACTIVE:
            return denied("observation-binding-changed")
        return await self._register_effects(
            op, ("binding", "kratos", "correlation"),
            person=owner, membership=None,
            binding=lambda: self._bindings.bind_identifiers(
                account_id=bound.account_id, identifiers=payload.identifiers
            ),
        )

    async def _register(self, op: Operation) -> Outcome:
        payload = cast(AccountRegistration, op.payload)
        existing_person = await self._bindings.person(payload.person_id)
        if existing_person is not None:
            # Registration never attaches to an EXISTING person — only the
            # bilateral link can (management.md); the one pass is an exact
            # replay under another id that adds and widens nothing.
            if await self._already_owned(payload) is not None:
                return complete(existing_person.person_id)
            if existing_person.lifecycle is PersonLifecycle.SUSPENDED:
                return denied("person-suspended")
            return denied("person-exists")
        person = ManagedPerson(
            person_id=payload.person_id, lifecycle=PersonLifecycle.ACTIVE
        )
        account = ManagedAccount(
            account_id=str(uuid4()),
            person_id=person.person_id,
            platform=next(iter(payload.identifiers)).platform,
            identifiers=payload.identifiers,
            state=AccountState.BOUND,
        )
        membership = ManagedMembership(
            person_id=person.person_id,
            scope=payload.scope,
            state=MembershipState.MEMBER,
            source="registration",
        )
        return await self._register_effects(
            op, ("binding", "membership", "kratos", "correlation"),
            person=person, membership=membership,
            binding=lambda: self._bindings.register(
                person=person, account=account, membership=membership
            ),
        )

    async def _already_owned(
        self, payload: AccountRegistration
    ) -> ManagedAccount | None:
        """The account this payload exactly re-describes — `None` when an identifier is unbound."""
        owned: ManagedAccount | None = None
        for ident in payload.identifiers:
            record = await self._bindings.record_for(account=ident)
            if record is None or record.person_id != payload.person_id:
                return None
            if owned is not None and record.account_id != owned.account_id:
                return None
            owned = record
        return owned

    async def _register_effects(
        self,
        op: Operation,
        steps: tuple[str, ...],
        *,
        person: ManagedPerson,
        membership: ManagedMembership | None,
        binding: StepEffect,
    ) -> Outcome:
        record = await _record(self._bindings, op, steps)
        if isinstance(record, Outcome):
            return record
        return await self._run_registration(
            record, person=person, binding=binding, membership=membership)

    async def _run_registration(
        self,
        record: OperationRecord,
        *,
        person: ManagedPerson,
        binding: StepEffect,
        membership: ManagedMembership | None,
    ) -> Outcome:
        outcome = await self._run_binding(record, "binding", binding)
        if outcome.status is OutcomeStatus.COMPLETE and membership is not None:
            outcome = await self._run_binding(
                record, "membership",
                lambda: self._bindings.set_membership(
                    person_id=membership.person_id, scope=membership.scope,
                    member=True, source=membership.source,
                ),
            )
        if outcome.status is OutcomeStatus.COMPLETE and "kratos" in record.steps:
            outcome, kratos_identity_id = await self._registry.ensure_identity(
                # Ownership is external_id, never a descriptive trait.
                # Persist the file social default; conflict read-back preserves preferences.
                external_id=person.person_id,
                traits={"display_name": person.display_name, "social": True},
            )
            if outcome.status is OutcomeStatus.COMPLETE and kratos_identity_id:
                await self._mark(record, "kratos")
                outcome = await self._run_binding(
                    record, "correlation", lambda: self._bindings.correlate_kratos(
                        person_id=person.person_id, kratos_identity_id=kratos_identity_id,
                    )
                )
        if outcome.status is not OutcomeStatus.COMPLETE:
            return await _fail(self._bindings, record, outcome)
        await _finish(self._bindings, record, OperationJournalState.COMPLETE,
                      "complete", person.person_id)
        return complete(person.person_id)

    async def _run_binding(
        self, record: OperationRecord, step: str, effect: StepEffect
    ) -> Outcome:
        """Run one journaled store effect, skipping it when the journal marks it done."""
        if not _pending(record, step):
            return complete()
        outcome = await effect()
        if outcome.status is OutcomeStatus.COMPLETE:
            await self._mark(record, step)
        return outcome

    async def _mark(self, record: OperationRecord, step: str) -> None:
        await _step_done(self._bindings, record, step)

    async def _suspend(self, op: Operation) -> Outcome:
        return await self._lifecycle(op, PersonLifecycle.SUSPENDED)

    async def _reinstate(self, op: Operation) -> Outcome:
        return await self._lifecycle(op, PersonLifecycle.ACTIVE)

    async def _lifecycle(self, op: Operation, to: PersonLifecycle) -> Outcome:
        person = await self._bindings.person(op.target.person_id or "")
        if person is None:
            return denied("unknown-person")
        record = await _record(
            self._bindings, op, ("binding", "kratos", "sessions")
        )
        if isinstance(record, Outcome):
            return record
        outcome = await self._run_binding(
            record, "binding",
            lambda: self._bindings.set_lifecycle(
                person_id=person.person_id, lifecycle=to
            ),
        )
        if outcome.status is OutcomeStatus.COMPLETE and person.kratos_identity_id:
            # The Kratos identity mirrors the hold: suspension gates real
            # session checks (state=inactive) and ends derived sessions;
            # reinstatement only flips state back.
            outcome = await self._run_binding(
                record, "kratos",
                lambda: self._set_state(person.person_id, to is PersonLifecycle.ACTIVE),
            )
            if outcome.status is OutcomeStatus.COMPLETE and to is PersonLifecycle.SUSPENDED:
                outcome = await self._run_binding(
                    record, "sessions",
                    lambda: self._registry.drop_sessions(external_id=person.person_id),
                )
        if outcome.status is not OutcomeStatus.COMPLETE:
            return await _fail(self._bindings, record, outcome)
        await _finish(self._bindings, record, OperationJournalState.COMPLETE,
                      "complete")
        return complete()

    async def _set_state(self, person_id: str, active: bool) -> Outcome:
        async with self._bindings.person_lock(person_id):  # Kratos writes an identity whole
            return await self._registry.set_state(external_id=person_id, active=active)

    async def _unlink(self, op: Operation) -> Outcome:
        """Everything of an unlink but its last step, which `apply` takes outside the lock."""
        payload = cast(Unlink, op.payload)
        account = op.target.account
        if account is None:
            raise ManagedError("unlink_account carries no account target")
        bound = await self._bindings.account_for(
            account.platform, account.kind, account.value,
        )
        # Holder-exact: the account's CURRENT owner must be both the
        # payload's expected person and the actor's person — nobody else
        # can retire someone else's binding.
        if (bound is None or bound.person_id != payload.expected_person
                or bound.person_id != op.actor.person_id):
            return denied("binding-mismatch")
        record = await _record(self._bindings, op, UNLINK_STEPS)
        if isinstance(record, Outcome):
            return record
        outcome = await self._run_binding(
            record, "binding",
            lambda: self._bindings.revoke_binding(account=account),
        )
        if outcome.status is OutcomeStatus.COMPLETE:
            outcome = await self._run_binding(
                record, "sessions",
                lambda: end_every_sign_in(self._bindings, self._registry, bound.person_id),
            )
        if outcome.status is OutcomeStatus.COMPLETE:
            outcome = await self._run_binding(
                record, "readback",
                lambda: self._binding_absent(account),
            )
        if outcome.status is not OutcomeStatus.COMPLETE:
            return await _fail(self._bindings, record, outcome)
        return complete()

    async def _proofs_taken(self, op: Operation, outcome: Outcome) -> Outcome:
        """An unlink ends with the proofs added through the account; a replay has ended."""
        if op.kind != "unlink_account" or outcome.status is not OutcomeStatus.COMPLETE:
            return outcome
        record = await self._bindings.operation(op.operation_id)
        if record is None or record.state is OperationJournalState.COMPLETE:
            return outcome
        if self._proofs is None:
            return await _fail(self._bindings, record, unavailable("proofs-unwired"))
        return await self._proofs.finish(record)

    async def _binding_absent(self, account: Identifier) -> Outcome:
        bound = await self._bindings.account_for(
            account.platform, account.kind, account.value)
        return complete() if bound is None else unavailable("read-back-mismatch")
