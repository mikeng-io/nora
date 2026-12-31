"""Change access statements with the member lists that go with them, and answer who may do what.
A change is in force with its commit. Missing live answers stay unavailable."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import replace

from nora.domain.access_contract import (
    ANYONE,
    Action,
    Effect,
    Identity,
    Question,
    ResourceAddress,
    Source,
    Statement,
    Subject,
    authored,
    derived_from,
    refusal,
)
from nora.domain.managed import (
    AccessQuestion,
    CheckResult,
    ManagedError,
    MembershipState,
    ObservationFreshness,
    OperationConflictError,
    OperationJournalState,
    OperationRecord,
    Outcome,
    OutcomeStatus,
    PersonLifecycle,
    Verdict,
    check_unavailable,
    complete,
    denied,
    incomplete,
    unavailable,
    unknown_scope,
)
from nora.domain.managed_ports import BindingStore, RoomsUnknownError, TopologySource
from nora.domain.management import (
    AccessChange,
    ActorKind,
    Delegation,
    Operation,
    RosterSync,
    Scope,
    ScopeKind,
)
from nora.people.app import roster_observations
from nora.people.app.managed_ops import (
    _AUTHORITY_KINDS,
    _REQUIRED_PERMIT,
    MEMBER_BY_HAND,
    StepEffect,
    StepEffects,
    _fail,
    _finish,
    _pending,
    _publication_refusal,
    _rebuild,
    _record,
    _recorded_replay,
    _ReplayOp,
    _revisions_fresh,
    _step_done,
    _steps_for,
    _unrecorded,
    close_recorded,
    in_one_change,
)
from nora.people.app.one_question import asked_together
from nora.people.app.senders import current_senders
from nora.people.domain.grant_store import GrantStore
from nora.people.domain.statement_record import StatementRecord

log = logging.getLogger("nora.people.managed")
_TREE_TRIES = 2  # how often a question is asked while the tree moves on under it


class AuthorityService:
    """Scoped grants, delegation, roster statement sync and batched `check_many`."""

    def __init__(
        self,
        bindings: BindingStore,
        statements: StatementRecord,
        grants: GrantStore,
        topology: TopologySource,
        freshness: ObservationFreshness | None = None,
    ) -> None:
        self._bindings = bindings
        self._statements = statements
        self._grants = grants
        self._topology = topology
        self._freshness = freshness or ObservationFreshness()

    async def _rooms_unknown(self) -> Outcome | None:
        """The answer where not every room is listed; the running Nora finishes what is owed."""
        return None if await self._topology.rooms_known() else unavailable("rooms-unknown")

    async def check(
        self, *, scope: Scope, person_id: str | None, permit: Action | str
    ) -> CheckResult:
        """One question of `check_many`."""
        return (await self.check_many((AccessQuestion(scope, person_id, Action(permit)),)))[0]

    async def check_many(
        self, questions: Sequence[AccessQuestion]
    ) -> tuple[CheckResult, ...]:
        """Check holds, known scopes and lifecycles once per person, then one
        `GrantStore.ask`. Missing live answers stay unavailable."""
        if not questions:
            return ()
        if (together := asked_together()) is not None:
            return await together.answer(questions, self._topology, self._answered)
        return await self._answered(questions)

    async def _answered(self, questions: Sequence[AccessQuestion]) -> tuple[CheckResult, ...]:
        try:
            return await self._check_many(questions)
        except ManagedError:
            raise
        except Exception as exc:  # noqa: BLE001 — fail closed without logging SQL parameters
            log.error("authority check failed: error=%s", type(exc).__name__)
            return tuple(check_unavailable("store-failure") for _ in questions)

    async def _check_many(self, questions: Sequence[AccessQuestion]) -> tuple[CheckResult, ...]:
        """Answers of one tree: where it moved on meanwhile, they are asked once more."""
        for _ in range(_TREE_TRIES):
            tree = await self._topology.refresh()
            results = await self._ask(questions)
            if await self._topology.refresh() == tree:
                return results
        return tuple(check_unavailable("grants-changing") for _ in questions)

    async def _ask(self, questions: Sequence[AccessQuestion]) -> tuple[CheckResult, ...]:
        senders = await current_senders(
            self._bindings, {q.person_id for q in questions if q.person_id is not None})
        addresses: dict[Scope, ResourceAddress | CheckResult] = {}
        results: list[CheckResult] = []
        asked: dict[int, Question] = {}
        for index, question in enumerate(questions):
            person_id = question.person_id
            if question.scope not in addresses:
                addresses[question.scope] = await self._place(question.scope)
            sender = senders[person_id] if person_id is not None else None
            address = addresses[question.scope]
            if isinstance(address, CheckResult):
                results.append(address)
            elif isinstance(sender, CheckResult):
                results.append(sender)
            else:
                asked[index] = Question(sender, False, question.action, address)
                results.append(check_unavailable("unanswered"))
        answers = await self._grants.ask(tuple(asked.values()), await self._topology.registry())
        for index, answer in zip(asked, answers, strict=True):
            results[index] = answer
        return tuple(results)

    async def _place(self, scope: Scope) -> ResourceAddress | CheckResult:
        """Where `scope` is, or the one answer to whatever is asked about it."""
        try:
            address = await self._topology.address_of(scope)
        except RoomsUnknownError:  # closes the rooms of that server, and nothing else asked
            return check_unavailable("rooms-unknown")
        return unknown_scope("scope-not-in-topology") if address is None else address

    async def apply(self, op: Operation) -> Outcome:
        try:
            async with self._bindings.mutation():
                return await self._apply(op)
        except OperationConflictError:
            return denied("operation-conflict")
        except ManagedError:
            raise
        except Exception:
            log.exception("authority store failed")
            return unavailable("store-failure")

    async def _apply(self, op: Operation) -> Outcome:
        refusal_out = await _publication_refusal(
            self._bindings,
            people=(op.actor.person_id, op.target.person_id),
            payload=op.payload,
            account=op.target.account,
            scope=op.target.scope,
        )
        if refusal_out is not None:
            return refusal_out
        stale = await _revisions_fresh(self._bindings, op)
        if stale is not None:
            return stale
        replay = await _recorded_replay(self._bindings, op)
        if replay is not None:
            return replay
        overtaken = await self._finish_earlier(op)
        if overtaken is not None:
            return overtaken
        scope = op.target.scope
        address = None if scope is None else await self._topology.address_of(scope)
        if scope is None or address is None:
            return await self._no_such_scope(scope)
        refuse = await self._actor_allowed(op, scope)
        if refuse is not None:
            return refuse
        promotion = await self._self_promotion(op)
        if promotion is not None:
            return promotion
        invalid = await self._validate_statements(op, address)
        if invalid is not None:
            return invalid
        outcome = await in_one_change(self._bindings, lambda: self._begun(op))
        await self.tree_follows()
        return outcome

    async def _no_such_scope(self, scope: Scope | None) -> Outcome:
        """A room that is not listed is absent only where every room is known."""
        room = scope is not None and scope.kind is ScopeKind.ROOM
        return (await self._rooms_unknown() if room else None) or denied("unknown-scope")

    async def _still_open(self) -> list[OperationRecord]:
        """Replay every unrecorded earlier change; those that may yet be written."""
        still = []
        for record, outcome in await self._replay_open(unrecorded_only=True):
            if outcome.status not in (OutcomeStatus.COMPLETE, OutcomeStatus.DENIED):
                current = await self._bindings.operation(record.operation_id) or record
                if _unrecorded(current):
                    still.append(current)
        return still

    async def statements_settled(self) -> bool:
        """Finish earlier changes, then whether the record holds every one a person made. The
        caller holds `bindings.mutation()`. A roster takes back only what its own list gave."""
        return not any(_pending(record, "record") for record in await self._still_open()
                       if record.kind != "sync_membership")

    async def _finish_earlier(self, op: Operation) -> Outcome | None:
        """Finish every unrecorded earlier change first: replayed after `op`, it would undo it."""
        for record in await self._still_open():
            earlier = _rebuild(record)
            if (
                earlier is not None
                and isinstance(earlier.payload, (AccessChange, Delegation))
                and isinstance(op.payload, (AccessChange, Delegation))
                and await self._canonical_subject(earlier.payload.subject)
                == await self._canonical_subject(op.payload.subject)
            ):
                return unavailable("earlier-change-unfinished")
        return None

    async def _validate_statements(
        self, op: Operation, address: ResourceAddress
    ) -> Outcome | None:
        """`refusal()` decides whether every statement is well formed, before journaling."""
        payload = op.payload
        if not isinstance(payload, (AccessChange, Delegation)):
            return None
        if (Action.MANAGE_ROOMS in payload.actions and op.kind in ("grant_access", "delegate")
                and not self._topology.rooms_on_record):
            # It would apply to nothing, and a release from before it reads no statement of it.
            return denied("rooms-at-host")
        registry = await self._topology.registry()
        subject = await self._canonical_subject(payload.subject)
        for action in sorted(payload.actions, key=lambda a: a.value):
            statement = Statement(
                subject=subject,
                action=action,
                resource=address,
                effect=payload.effect,
                source=authored(),
            )
            reason = refusal(statement, registry)
            if reason is not None:
                return denied(reason.value)
        return None

    async def _admit_observation(self, op: Operation) -> Outcome | None:
        """One freshness policy, one durable mark."""
        if op.kind != "sync_membership":
            return None
        payload = op.payload
        if not isinstance(payload, RosterSync) or op.target.scope is None:
            raise ManagedError("sync_membership names a scope and a RosterSync")
        refuse = self._observation_refusal(payload)
        if refuse is not None:
            return refuse
        return await roster_observations.accept(self._bindings, op, payload)

    async def list_stopped(self, op: Operation, payload: RosterSync, unnamed: int) -> None:
        """Keep that so many on a list nobody could take over are unknown. The caller holds
        `bindings.mutation()`; a list that proves nothing tells nothing here either."""
        if unnamed and self._observation_refusal(payload) is None:
            await roster_observations.stopped(self._bindings, op, payload, unnamed)

    def _observation_refusal(self, payload: RosterSync) -> Outcome | None:
        if not self._freshness.instant(payload.observed_ms):
            return unavailable(
                "observation-future"
                if isinstance(payload.observed_ms, int) and payload.observed_ms > 0
                else "observation-undated"
            )
        if payload.complete and not self._freshness.departure(payload.observed_ms):
            return unavailable("observation-stale")
        return None

    async def _sync_superseded(self, effect: _ReplayOp) -> bool:
        """Whether a journaled roster's warrant died: newer evidence accepted, or never dated."""
        if effect.kind != "sync_membership" or not isinstance(effect.payload, RosterSync):
            return False
        if not effect.service or effect.payload.observed_ms <= 0:
            return True
        mark = await self._bindings.observation_for(
            service=effect.service,
            collection=effect.payload.collection,
            scope=effect.scope,
        )
        return mark is not None and mark.observed_ms > effect.payload.observed_ms

    async def apply_replay(self, record: OperationRecord) -> Outcome:
        """Resume pending steps on the existing journal. Authority was checked at commitment, so
        later revocation cannot prevent finishing committed intent."""
        try:
            async with self._bindings.mutation():
                return await self._replay_current(record)
        except ManagedError:
            raise
        except Exception:
            log.exception("authority replay failed")
            return unavailable("store-failure")

    async def _replay_current(self, record: OperationRecord) -> Outcome:
        current = await self._bindings.operation(record.operation_id)
        if (
            current is None
            or current.kind != record.kind
            or current.snapshot != record.snapshot
        ):
            return denied("journal-conflict")
        effect = _rebuild(current)
        if effect is None:
            return denied("invalid-journal-effect")
        effect = await self._canonicalize_effect(effect)
        refusal_out = await _publication_refusal(
            self._bindings,
            people=(effect.person_id,),
            payload=effect.payload,
            scope=effect.scope,
        )
        if refusal_out is not None:
            return refusal_out
        if current.state is OperationJournalState.COMPLETE:
            return complete("replayed")
        if await self._sync_superseded(effect):
            await _finish(
                self._bindings,
                current,
                OperationJournalState.COMPLETE,
                "superseded",
                "newer-observation-accepted",
            )
            return complete("superseded")
        return await self._resumed(effect, current)

    async def _canonicalize_effect(self, effect: _ReplayOp) -> _ReplayOp:
        """A journaled effect's subjects resolve through stable aliases."""
        payload = effect.payload
        if isinstance(payload, (AccessChange, Delegation)):
            payload = replace(
                payload, subject=await self._canonical_subject(payload.subject)
            )
        person_id = effect.person_id
        if person_id is not None:
            person_id = await self._canonical(person_id)
        return replace(effect, person_id=person_id, payload=payload)

    async def _canonical(self, person_id: str) -> str:
        return (await self._bindings.canonical_person(person_id)) or person_id

    async def _canonical_subject(self, subject: Subject) -> Subject:
        if subject is ANYONE:
            return ANYONE
        return Identity(await self._canonical(subject.id))

    async def _actor_allowed(self, op: Operation, scope: Scope) -> Outcome | None:
        """`None` when the actor's standing holds at commitment; an `Outcome` is the refusal."""
        actor = op.actor
        if actor.kind is ActorKind.INSTALLATION:
            return None
        if actor.kind is ActorKind.SERVICE:
            return None
        if actor.person_id is None:
            return denied("actor-carries-no-person")
        lifecycle = await self._bindings.person_lifecycle(actor.person_id)
        if lifecycle is not PersonLifecycle.ACTIVE:
            return denied("actor-suspended")
        if actor.kind is ActorKind.OPERATOR:
            action = _REQUIRED_PERMIT[op.kind]
            verdict = await self.check(
                scope=scope, person_id=actor.person_id, permit=action
            )
            if verdict.verdict is Verdict.UNAVAILABLE:
                return unavailable("actor-check-unavailable")
            if not verdict.allowed:
                return denied(
                    f"actor-lacks-{action.value}:{verdict.detail or verdict.verdict.value}"
                )
        elif actor.kind is ActorKind.HOLDER:
            account = (
                await self._bindings.account_for(
                    actor.account.platform,
                    actor.account.kind,
                    actor.account.value,
                )
                if actor.account
                else None
            )
            if account is None or account.person_id != actor.person_id:
                return denied("holder-binding-absent")
        return None

    async def _self_promotion(self, op: Operation) -> Outcome | None:
        """Nobody writes a management action for themselves or lifts a deny of one, by any alias."""
        lifts = (op.kind == "revoke_delegation" and isinstance(op.payload, Delegation)
                 and op.payload.effect is Effect.DENY)
        if (
            not (op.kind == "delegate" or lifts)
            or op.actor.kind is not ActorKind.OPERATOR
            or op.actor.person_id is None
            or not isinstance(op.payload, Delegation)
            or not isinstance(op.payload.subject, Identity)
        ):
            return None
        if await self._canonical(op.payload.subject.id) == await self._canonical(
            op.actor.person_id
        ):
            return denied("operator-self-promotion")
        return None

    async def _begun(self, op: Operation) -> Outcome:
        """Journal and carry out a new operation, inside the change it is one with."""
        refused = await self._admit_observation(op)
        if refused is not None:
            return refused
        record = await _record(self._bindings, op, _steps_for(op))
        if isinstance(record, Outcome):
            return record
        effect = _rebuild(record)
        if effect is None:
            raise ManagedError("an authority operation names a scope target")
        return await self._carried_out(await self._canonicalize_effect(effect), record)

    async def _resumed(self, effect: _ReplayOp, record: OperationRecord) -> Outcome:
        """Carry out what an operation left owed, or say in its record why it comes to nothing."""
        outcome = await in_one_change(
            self._bindings, lambda: self._carried_out(effect, replace(record)))
        await self.tree_follows()
        if outcome.status in (OutcomeStatus.COMPLETE, OutcomeStatus.INCOMPLETE):
            return outcome
        if (outcome.status is OutcomeStatus.DENIED and effect.kind != "sync_membership"
                and _pending(record, "record")):
            # Refused with nothing applied: left open, it would hold up every later change.
            await _finish(self._bindings, record, OperationJournalState.COMPLETE,
                          outcome.status.value, outcome.detail)
            return outcome
        return await _fail(self._bindings, record, outcome)

    async def _carried_out(self, effect: _ReplayOp, record: OperationRecord) -> Outcome:
        if effect.kind == "sync_membership":
            outcome = await self._sync_effects(effect, record)
        else:
            outcome = await self._statement_effects(effect, record)
        if outcome.status is OutcomeStatus.COMPLETE:
            await _finish(self._bindings, record, OperationJournalState.COMPLETE, "complete")
        return outcome

    async def _owed(self, record: OperationRecord, why: Outcome) -> Outcome:
        """Leave the rest of `record` to whoever knows every room."""
        await _finish(self._bindings, record, OperationJournalState.INCOMPLETE,
                      why.status.value, why.detail)
        return incomplete(why.detail)

    async def tree_follows(self) -> None:
        """Have who is listed in a room as it is on record now; the next pass looks again."""
        try:
            await self._topology.refresh(anew=True)
        except Exception as exc:  # noqa: BLE001 — never undo or misname a finished change
            log.warning("the tree does not follow the statements yet: %s", type(exc).__name__)

    async def _run_step(
        self, record: OperationRecord, step: str, effect: StepEffect
    ) -> Outcome:
        if not _pending(record, step):
            return complete()
        outcome = await effect()
        if outcome.status is OutcomeStatus.COMPLETE:
            await _step_done(self._bindings, record, step)
        return outcome

    async def _run_batch(
        self, record: OperationRecord, step: str, effects: StepEffects
    ) -> Outcome:
        """One journaled step of several idempotent calls — done only after ALL apply."""
        if not _pending(record, step):
            return complete()
        for effect in effects():
            outcome = await effect
            if outcome.status is not OutcomeStatus.COMPLETE:
                return outcome
        await _step_done(self._bindings, record, step)
        return complete()

    async def _statement_effects(
        self, effect: _ReplayOp, record: OperationRecord
    ) -> Outcome:
        payload = effect.payload
        if not isinstance(payload, (AccessChange, Delegation)):
            raise ManagedError(f"{effect.kind} payload is {type(payload).__name__}")
        outcome = await self._run_step(
            record,
            "record",
            lambda: self._record_statement_change(effect, payload),
        )
        if outcome.status is OutcomeStatus.COMPLETE and isinstance(payload, AccessChange):
            outcome = await self._run_step(
                record, "binding", lambda: self._room_member(effect, payload, record))
        return outcome

    async def _room_member(
        self, effect: _ReplayOp, payload: AccessChange, record: OperationRecord,
    ) -> Outcome:
        """Who is let into a room by hand is also on its member list, until that is taken back."""
        if (effect.scope.kind is not ScopeKind.ROOM or payload.effect is not Effect.ALLOW
                or Action.VIEW not in payload.actions or payload.subject is ANYONE):
            return complete()
        if effect.kind == "grant_access":
            return await self._bindings.set_membership(
                person_id=payload.subject.id, scope=effect.scope, member=True,
                source=MEMBER_BY_HAND)
        # Whoever still holds a room that is not listed here has not left its unit.
        if (unknown := await self._rooms_unknown()) is not None:
            return await self._owed(record, unknown)
        address = await self._topology.address_of(effect.scope)
        for held in await self._bindings.memberships_for(payload.subject.id):
            # A room the topology no longer knows has no other id to match.
            if MEMBER_BY_HAND in held.sources and (held.scope == effect.scope or (
                    address is not None
                    and await self._topology.address_of(held.scope) == address)):
                dropped = await self._bindings.drop_membership_support(
                    person_id=payload.subject.id, scope=held.scope, source=MEMBER_BY_HAND)
                if dropped.status is not OutcomeStatus.COMPLETE:
                    return dropped
        return complete()

    async def _record_statement_change(
        self, effect: _ReplayOp, payload: AccessChange | Delegation
    ) -> Outcome:
        address = await self._topology.address_of(effect.scope)
        if address is None:
            return await self._no_such_scope(effect.scope)
        subject = await self._canonical_subject(payload.subject)
        stmts = tuple(
            Statement(
                subject=subject,
                action=action,
                resource=address,
                effect=payload.effect,
                source=authored(),
            )
            for action in sorted(payload.actions, key=lambda a: a.value)
        )
        adding = effect.kind in ("grant_access", "delegate")
        return await self._statements.change(
            add=stmts if adding else (),
            release=() if adding else stmts,
            operation_id=effect.operation_id,
        )

    async def _sync_effects(
        self, effect: _ReplayOp, record: OperationRecord
    ) -> Outcome:
        payload = effect.payload
        if not isinstance(payload, RosterSync):
            raise ManagedError(f"{effect.kind} payload is {type(payload).__name__}")
        if _pending(record, "record"):
            refuse = self._observation_refusal(payload)
            if refuse is not None:
                return refuse
        whole = _pending(record, "record")
        joined: set[str] = set()
        # Listed and suspended: the list gives them nothing and takes nothing from them.
        kept: set[str] = set()
        unnamed = 0
        for ident in payload.members:
            owner, counts = await roster_observations.listed_owner(self._bindings, ident)
            unnamed += not counts
            if owner is not None:
                (joined if counts else kept).add(owner)
        scope = effect.scope
        source = derived_from(effect.sync_source)

        outcome = await self._run_step(
            record,
            "record",
            lambda: self._record_sync_change(effect, payload, joined, kept, source),
        )
        if outcome.status is not OutcomeStatus.COMPLETE:
            return outcome

        retracted: set[str] = set()
        if payload.complete and _pending(record, "binding"):
            for m in await self._bindings.members_of(scope):
                if (
                    m.state is MembershipState.MEMBER
                    and effect.sync_source in m.sources
                    and m.person_id not in joined | kept
                ):
                    retracted.add(m.person_id)
        if retracted and (unknown := await self._rooms_unknown()) is not None:
            return await self._owed(record, unknown)
        outcome = await self._run_batch(
            record,
            "binding",
            lambda: [
                *(
                    self._bindings.drop_membership_support(
                        person_id=p, scope=scope, source=effect.sync_source
                    )
                    for p in sorted(retracted)
                ),
                *(
                    self._bindings.set_membership(
                        person_id=p,
                        scope=scope,
                        member=True,
                        source=effect.sync_source,
                    )
                    for p in sorted(joined)
                ),
            ],
        )
        if outcome.status is not OutcomeStatus.COMPLETE:
            return outcome
        return await roster_observations.settle(
            self._bindings, effect, payload, unnamed, whole=whole)

    async def _record_sync_change(
        self,
        effect: _ReplayOp,
        payload: RosterSync,
        joined: set[str],
        kept: set[str],
        source: Source,
    ) -> Outcome:
        address = await self._topology.address_of(effect.scope)
        if address is None:
            return await self._no_such_scope(effect.scope)
        add = tuple(
            Statement(
                subject=Identity(person_id),
                action=action,
                resource=address,
                effect=Effect.ALLOW,
                source=source,
            )
            for person_id in sorted(joined)
            for action in (Action.SPEAK, Action.VIEW)
        )
        release: list[Statement] = []
        if payload.complete:
            for statement in await self._statements.all_statements():
                if (
                    statement.resource == address
                    and statement.source == source
                    and statement.effect is Effect.ALLOW
                    and statement.action in (Action.SPEAK, Action.VIEW)
                    and isinstance(statement.subject, Identity)
                    and statement.subject.id not in joined | kept
                ):
                    release.append(statement)
        return await self._statements.change(
            add=add, release=release, operation_id=effect.operation_id)

    async def reconcile(self) -> tuple[OperationRecord, ...]:
        """Resume every authority operation that left something owed."""
        async with self._bindings.mutation():
            return await self._reconcile()

    async def _replay_open(
        self, *, unrecorded_only: bool
    ) -> list[tuple[OperationRecord, Outcome]]:
        """Replay the open authority operations, oldest first."""
        replayed: list[tuple[OperationRecord, Outcome]] = []
        for record in await self._bindings.incomplete_operations():
            if record.kind not in _AUTHORITY_KINDS or (unrecorded_only and not _unrecorded(record)):
                continue
            try:
                outcome = await self._replay_current(record)
            except ManagedError:
                raise
            except Exception:
                log.exception("authority replay failed")
                outcome = unavailable("store-failure")
            replayed.append((record, outcome))
        return replayed

    async def _reconcile(self) -> tuple[OperationRecord, ...]:
        finished: list[OperationRecord] = []
        for record, outcome in await self._replay_open(unrecorded_only=False):
            if outcome.status is OutcomeStatus.COMPLETE:
                current = await self._bindings.operation(record.operation_id)
                if current is not None and current.state is OperationJournalState.COMPLETE:
                    finished.append(current)
        await close_recorded(self._bindings)
        await self.tree_follows()
        return tuple(finished)
