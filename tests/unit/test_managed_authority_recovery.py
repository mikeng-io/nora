"""An access change whose acknowledgment was lost never overtakes a later one."""

from __future__ import annotations

from nora.domain.access_contract import Action, Effect, Identity
from nora.domain.managed import OutcomeStatus, Verdict
from nora.domain.management import AccessChange, Target, TargetKind
from nora.testing.managed import FakeBindingStore
from tests.unit.test_managed_authority import (
    PERSON,
    ROOM,
    _grant_operator,
    _op,
    _person,
    _service,
)


class _StepsLost(FakeBindingStore):
    """A process that dies after writing an effect and before its journal says so."""

    losing = False

    async def update_operation(self, record):
        if self.losing:
            raise RuntimeError("generated crash")
        await super().update_operation(record)


async def _a_grant_whose_acknowledgment_was_lost():
    store, statements, _grants, service = _service(store=_StepsLost())
    await _grant_operator(store, statements, service, Action.MANAGE_GRANTS)
    await _person(store, PERSON)
    payload = AccessChange(
        effect=Effect.ALLOW,
        subject=Identity(PERSON),
        actions=frozenset({Action.SPEAK, Action.VIEW}),
    )
    target = Target(kind=TargetKind.SCOPE, scope=ROOM)

    def change(operation_id, kind):
        return _op(operation_id, kind, target=target, payload=payload)

    store.losing = True
    lost = await service.apply(change("generated-old-grant", "grant_access"))
    assert lost.status is not OutcomeStatus.COMPLETE
    store.losing = False
    return store, statements, service, change


async def test_a_grant_whose_acknowledgment_was_lost_cannot_return_after_a_later_revoke():
    store, statements, service, change = await _a_grant_whose_acknowledgment_was_lost()
    later = await service.apply(change("generated-later-revoke", "revoke_access"))
    assert later.status is OutcomeStatus.COMPLETE
    await service.reconcile()
    assert Identity(PERSON) not in {s.subject for s in await statements.all_statements()}
    assert all(not m.sources for m in await store.memberships_for(PERSON))
    assert (
        await service.check(scope=ROOM, person_id=PERSON, permit="speak")
    ).verdict is Verdict.DENIED


async def test_a_change_waits_while_an_earlier_one_about_the_same_person_cannot_finish():
    store, _statements, service, change = await _a_grant_whose_acknowledgment_was_lost()
    store.losing = True
    waiting = await service.apply(change("generated-later-revoke", "revoke_access"))
    assert waiting.detail == "earlier-change-unfinished"
    assert await store.operation("generated-later-revoke") is None
