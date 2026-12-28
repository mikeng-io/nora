"""The mark that an accepted member list leaves: which of a source's lists is the newest, and how
many on it are nobody Nora knows. A room isn't read as wholly known while that is above zero."""

from __future__ import annotations

from dataclasses import replace

from nora.domain.identity import Identifier
from nora.domain.managed import (
    ManagedError,
    Outcome,
    OutcomeStatus,
    PersonLifecycle,
    SourceObservation,
    complete,
    unavailable,
)
from nora.domain.managed_ports import BindingStore
from nora.domain.management import Operation, RosterSync
from nora.people.app.managed_ops import _effect_digest, _op_snapshot, _ReplayOp


async def listed_owner(bindings: BindingStore, ident: Identifier) -> tuple[str | None, bool]:
    """Who holds a listed account, and whether they count: a suspended owner stays, uncounted."""
    account = await bindings.account_for(ident.platform, ident.kind, ident.value)
    if account is None:
        return None, False
    lifecycle = await bindings.person_lifecycle(account.person_id)
    return account.person_id, lifecycle is PersonLifecycle.ACTIVE


async def accept(bindings: BindingStore, op: Operation, payload: RosterSync) -> Outcome | None:
    """Record `op` as its source's newest list, or say why it isn't. The count only rises here:
    what the list says is not in force yet."""
    if op.target.scope is None:
        raise ManagedError("a member list names its scope")
    observed = SourceObservation(
        service=str(op.actor.service_id or ""), collection=payload.collection,
        scope=op.target.scope, observed_ms=payload.observed_ms, operation_id=op.operation_id,
        effect=_effect_digest(_op_snapshot(op)), platform=_platform(payload))
    mark = await bindings.observation_for(
        service=observed.service, collection=observed.collection, scope=observed.scope)
    if mark is not None:
        if mark.observed_ms > observed.observed_ms:
            return unavailable("observation-superseded")
        if mark.observed_ms == observed.observed_ms and (
            mark.operation_id != observed.operation_id or mark.effect != observed.effect
        ):
            return unavailable("observation-conflict")
        unnamed = 0
        for ident in payload.members:
            unnamed += not (await listed_owner(bindings, ident))[1]
        # It will stand for what this list last said, and until it is in force it says no less.
        raised: int | None = unnamed
        for said in (mark, *await _since(bindings, mark)):
            raised = None if raised is None else _raised(said.unnamed, raised)
        observed = replace(
            observed, unnamed=raised, platform=observed.platform or mark.platform)
    recorded = await bindings.record_observation(observed)
    return None if recorded.status is OutcomeStatus.COMPLETE else recorded


async def settle(
    bindings: BindingStore, effect: _ReplayOp, payload: RosterSync, unnamed: int, *, whole: bool,
) -> Outcome:
    """Once the list is in force: its own count, where all of it was put in force as counted.
    A partial list, or one finished later, proves nobody gone and only raises it."""
    mark = await bindings.observation_for(
        service=effect.service, collection=payload.collection, scope=effect.scope)
    if mark is None or mark.operation_id != effect.operation_id:
        return complete()  # Something newer was said of the room.
    counted = unnamed if whole and payload.complete else _raised(mark.unnamed, unnamed)
    if counted == mark.unnamed:
        return complete()
    return await bindings.record_observation(replace(mark, unnamed=counted))


async def stopped(
    bindings: BindingStore, op: Operation, payload: RosterSync, unnamed: int,
) -> Outcome:
    """A list that could not be taken over still tells that somebody unknown is there. Its instant
    stays free, so that the same list can be accepted later."""
    if op.target.scope is None:
        raise ManagedError("a member list names its scope")
    service = str(op.actor.service_id or "")
    mark = await bindings.observation_for(
        service=service, collection=payload.collection, scope=op.target.scope)
    if mark is None:
        mark = SourceObservation(
            service, payload.collection, op.target.scope, max(1, payload.observed_ms - 1),
            op.operation_id, "stopped", platform=_platform(payload))
    elif mark.observed_ms > payload.observed_ms:
        return complete()  # An older list than the accepted one tells nothing new.
    for told in (mark, *await _since(bindings, mark)):
        # Under this operation, so that an earlier list which is finished later lowers nothing.
        recorded = await bindings.record_observation(replace(
            told, unnamed=_raised(told.unnamed, unnamed), operation_id=op.operation_id))
        if recorded.status is not OutcomeStatus.COMPLETE:
            return recorded
    return complete()


async def _since(bindings: BindingStore, mark: SourceObservation) -> list[SourceObservation]:
    """What the same source said of the same collection for other scopes after `mark`."""
    return [other for other in await bindings.member_list_marks()
            if (other.service, other.collection) == (mark.service, mark.collection)
            and other.scope != mark.scope and other.observed_ms >= mark.observed_ms]


def _platform(payload: RosterSync) -> str | None:
    named = {ident.platform for ident in payload.members}
    return next(iter(named)) if len(named) == 1 else None


def _raised(before: int | None, now: int) -> int | None:
    """What was never counted stays so: it is not zero."""
    return None if before is None else max(before, now)
