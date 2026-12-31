"""An operator's nickname for somebody in one scope, resumed where a write was cut off."""

from __future__ import annotations

import logging
from typing import Any, cast

from nora.domain.managed import (
    ManagedError,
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
from nora.domain.managed_ports import BindingStore
from nora.domain.management import (
    Actor,
    ActorKind,
    Operation,
    ProfileEdit,
    Scope,
    ScopeKind,
)
from nora.people.app.managed_authority import AuthorityService
from nora.people.app.managed_ops import (
    _fail,
    _finish,
    _journal_after_failure,
    _pending,
    _publication_refusal,
    _record,
    _recorded_replay,
    _revisions_fresh,
    _step_done,
)

log = logging.getLogger("nora.people.managed")

_REFUSED = "operation not wired in this slice"
_PROFILE_KIND = "update_profile"
_SCOPED_STEPS = ("profile", "readback")


class ScopedProfileService:
    """Store nicknames under canonical person and exact scope. Partition journal ordering by scope
    so replay cannot overwrite sibling names."""

    def __init__(
        self,
        bindings: BindingStore,
        authority: AuthorityService,
    ) -> None:
        self._bindings = bindings
        self._authority = authority

    async def apply(self, op: Operation) -> Outcome:
        try:
            async with self._bindings.mutation():
                return await self._apply(op)
        except OperationConflictError:
            # Two first-commitments raced one operation_id and the journal
            # recorded the other effect.
            return denied("operation-conflict")
        except ManagedError:
            raise
        except Exception:
            log.exception("scoped profile update failed")
            recorded = await _journal_after_failure(self._bindings, op)
            return recorded if recorded is not None else unavailable("store-failure")

    async def _apply(self, op: Operation) -> Outcome:
        """Inside the caller's mutation gate — actor, binding and permit revalidated."""
        payload = op.payload
        if (op.kind != _PROFILE_KIND
                or op.actor.kind is not ActorKind.OPERATOR
                or not isinstance(payload, ProfileEdit)):
            return denied(_REFUSED)
        if not payload.nickname.strip():
            return denied("nickname-required")
        people = tuple(
            pid for pid in (op.actor.person_id, op.target.person_id)
            if pid is not None
        )
        refusal = await _publication_refusal(
            self._bindings, people=people, payload=payload)
        if refusal is not None:
            return refusal
        stale = await _revisions_fresh(self._bindings, op)
        if stale is not None:
            return stale
        replay = await _recorded_replay(self._bindings, op)
        if replay is not None:
            return replay
        scope = payload.scope
        allowed = await self._actor_allowed(scope, op.actor)
        if allowed is not None:
            return allowed
        person_id = cast(str, op.target.person_id)
        person = await self._bindings.person(person_id)
        if person is None:
            return denied("unknown-person")
        if person.lifecycle is not PersonLifecycle.ACTIVE:
            return denied("person-suspended")
        record = await _record(self._bindings, op, _SCOPED_STEPS)
        if isinstance(record, Outcome):
            return record
        return await self._run_steps(record)

    async def _actor_allowed(
        self, scope: Scope, actor: Actor
    ) -> Outcome | None:
        verdict = await self._authority.check(
            scope=scope, person_id=cast(str, actor.person_id),
            permit="manage_members")
        if verdict.verdict is Verdict.UNAVAILABLE:
            return unavailable("actor-check-unavailable")
        if verdict.verdict is Verdict.UNKNOWN_SCOPE:
            return denied("unknown-scope")
        if not verdict.allowed:
            return denied(
                f"actor-lacks-manage_members:{verdict.detail or verdict.verdict.value}")
        return None

    async def _run_steps(self, record: OperationRecord) -> Outcome:
        """store write -> read-back, skipping journaled-done steps."""
        snapshot = dict(record.snapshot)
        person_id = snapshot["target_person"]
        nickname = snapshot["nickname"]
        scope_row = snapshot["profile_scope"]
        scope = Scope(ScopeKind(scope_row["kind"]), scope_row["id"])
        if await self._bindings.canonical_person(person_id) != person_id:
            await _finish(self._bindings, record, OperationJournalState.COMPLETE,
                          "denied", "profile-target-changed")
            return denied("profile-target-changed")
        newest = await self._bindings.latest_profile_operation(
            person_id, scope=scope)
        if newest is not None and newest.operation_id != record.operation_id:
            # The journal's order is the intents' order for THIS
            # (person, scope): a later journaled edit owns the nickname,
            # so this replay writes nothing over it.
            await _finish(self._bindings, record, OperationJournalState.COMPLETE,
                          "denied", "superseded")
            return denied("superseded")
        outcome = await self._step(
            record, "profile",
            lambda: self._bindings.set_scoped_name(
                person_id=person_id, scope=scope, nickname=nickname,
                operation_id=record.operation_id))
        if outcome.status is OutcomeStatus.COMPLETE:
            outcome = await self._step(
                record, "readback",
                lambda: self._readback(person_id, scope, nickname))
        if outcome.status is OutcomeStatus.COMPLETE:
            await _finish(self._bindings, record, OperationJournalState.COMPLETE,
                          "complete")
            return complete()
        if outcome.status is OutcomeStatus.DENIED:
            await _finish(self._bindings, record, OperationJournalState.COMPLETE,
                          "denied", outcome.detail)
            return outcome
        return await _fail(self._bindings, record, outcome)

    async def _step(
        self, record: OperationRecord, step: str, effect: Any
    ) -> Outcome:
        if not _pending(record, step):
            return complete()
        outcome = await effect()
        if outcome.status is OutcomeStatus.COMPLETE:
            await _step_done(self._bindings, record, step)
        return outcome

    async def _readback(
        self, person_id: str, scope: Scope, nickname: str
    ) -> Outcome:
        """Success only when the stored row reads the intended nickname."""
        actual = await self._bindings.scoped_name_for(
            person_id=person_id, scope=scope)
        if actual == nickname:
            return complete()
        return unavailable("read-back-mismatch")

    async def reconcile(self) -> tuple[OperationRecord, ...]:
        """Resume every nickname still owed after a restart."""
        async with self._bindings.mutation():
            return await self._reconcile()

    async def _reconcile(self) -> tuple[OperationRecord, ...]:
        finished: list[OperationRecord] = []
        for record in await self._bindings.incomplete_operations():
            if record.kind != _PROFILE_KIND:
                continue
            try:
                outcome = await self._run_steps(record)
            except ManagedError:
                raise
            except Exception:
                log.exception("scoped profile replay failed")
                outcome = unavailable("store-failure")
            if outcome.status is OutcomeStatus.COMPLETE:
                current = await self._bindings.operation(record.operation_id)
                if (current is not None
                        and current.state is OperationJournalState.COMPLETE):
                    finished.append(current)
        return tuple(finished)
