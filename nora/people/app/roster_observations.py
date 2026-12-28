"""The mark that an accepted member list leaves: which of a source's lists is the newest, and how
many on it are nobody Nora knows. A room isn't read as wholly known while that is above zero."""

from __future__ import annotations

from dataclasses import replace

from nora.domain.managed import (
    ManagedError,
    Outcome,
    OutcomeStatus,
    SourceObservation,
    complete,
    unavailable,
)
from nora.domain.managed_ports import BindingStore
from nora.domain.management import Operation, RosterSync
from nora.people.app.managed_ops import _effect_digest, _op_snapshot, _ReplayOp


async def accept(bindings: BindingStore, op: Operation, payload: RosterSync) -> Outcome | None:
    """Record `op` as its source's newest list, or say why it isn't. The count only rises here:
    what the list says is not in force yet."""
    if op.target.scope is None:
        raise ManagedError("a member list names its scope")
    observed = SourceObservation(
        service=str(op.actor.service_id or ""), collection=payload.collection,
        scope=op.target.scope, observed_ms=payload.observed_ms, operation_id=op.operation_id,
        effect=_effect_digest(_op_snapshot(op)))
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
            unnamed += await bindings.account_for(
                ident.platform, ident.kind, ident.value) is None
        observed = replace(observed, unnamed=_raised(mark.unnamed, unnamed))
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
        return complete()  # A newer list speaks for the room.
    counted = unnamed if whole and payload.complete else _raised(mark.unnamed, unnamed)
    if counted == mark.unnamed:
        return complete()
    return await bindings.record_observation(replace(mark, unnamed=counted))


def _raised(before: int | None, now: int) -> int | None:
    """What was never counted stays so: it is not zero."""
    return None if before is None else max(before, now)
