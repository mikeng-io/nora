"""An access change is whole or not there, and one that is owed never overtakes a later one."""

from __future__ import annotations

import pytest

from nora.domain.access_contract import Action, Effect, Identity
from nora.domain.managed import OutcomeStatus, Verdict, denied, unavailable
from nora.domain.management import AccessChange, Target, TargetKind
from tests.unit.test_managed_authority import (
    PERSON,
    ROOM,
    SPACE_ROOM,
    UNIT_ADDR,
    _grant_operator,
    _op,
    _person,
    _service,
    left_open,
)

BOTH = AccessChange(effect=Effect.ALLOW, subject=Identity(PERSON),
                    actions=frozenset({Action.SPEAK, Action.VIEW}))


def _change(operation_id, kind):
    return _op(operation_id, kind, target=Target(kind=TargetKind.SCOPE, scope=ROOM), payload=BOTH)


async def _world():
    store, statements, _grants, service = _service()
    await _grant_operator(store, statements, service, Action.MANAGE_GRANTS)
    await _person(store, PERSON)

    async def of_theirs():
        """What each store holds of the person."""
        return (
            {s.action for s in await statements.all_statements() if s.subject == BOTH.subject},
            {m.scope for m in await store.memberships_for(PERSON) if m.sources})

    return store, statements, service, of_theirs


@pytest.mark.parametrize("lost", ["record_operation", "change", "set_membership",
                                  "drop_membership_support", "update_operation"])
@pytest.mark.parametrize("kind", ["grant_access", "revoke_access"])
async def test_a_change_that_fails_on_its_way_leaves_every_store_as_it_was(
    monkeypatch, kind, lost,
):
    store, statements, service, of_theirs = await _world()
    if kind == "revoke_access":
        assert (await service.apply(_change("generated-before", "grant_access"))
                ).status is OutcomeStatus.COMPLETE
    before, holder = await of_theirs(), statements if lost == "change" else store
    write = getattr(holder, lost)

    async def dies(*told, **asked):
        await write(*told, **asked)
        raise RuntimeError("generated crash")

    monkeypatch.setattr(holder, lost, dies)
    outcome = await service.apply(_change("generated-change", kind))
    if lost == ("drop_membership_support" if kind == "grant_access" else "set_membership"):
        assert outcome.status is OutcomeStatus.COMPLETE  # no step of this change
        return
    assert (outcome.status, outcome.detail) == (OutcomeStatus.UNAVAILABLE, "store-failure")
    assert await store.operation("generated-change") is None
    assert await of_theirs() == before

    monkeypatch.undo()
    assert (await service.apply(_change("generated-change", kind))
            ).status is OutcomeStatus.COMPLETE
    assert await of_theirs() == (
        (BOTH.actions, {ROOM}) if kind == "grant_access" else (set(), set()))


@pytest.mark.parametrize("answer", [denied("generated"), unavailable("generated")])
async def test_a_change_that_is_refused_on_its_way_leaves_no_record_of_itself(monkeypatch, answer):
    store, _statements, service, of_theirs = await _world()

    async def refused(**_asked):
        return answer

    monkeypatch.setattr(store, "set_membership", refused)
    assert await service.apply(_change("generated-change", "grant_access")) == answer
    assert await store.operation("generated-change") is None
    assert await of_theirs() == (set(), set())


async def test_what_was_owed_is_carried_out_as_a_whole_or_stays_owed(monkeypatch):
    store, _statements, service, of_theirs = await _world()
    await left_open(store, _change("generated-owed", "grant_access"))

    async def dies(**_asked):
        raise RuntimeError("generated crash")

    with monkeypatch.context() as broken:
        broken.setattr(store, "set_membership", dies)
        assert await service.reconcile() == ()
    assert await of_theirs() == (set(), set())
    [owed] = await store.incomplete_operations()
    assert owed.steps["record"] == owed.steps["binding"] == "pending"
    assert [one.operation_id for one in await service.reconcile()] == ["generated-owed"]
    assert await of_theirs() == (BOTH.actions, {ROOM})


async def test_a_grant_that_was_left_open_cannot_return_after_a_later_revoke():
    store, _statements, service, of_theirs = await _world()
    await left_open(store, _change("generated-old-grant", "grant_access"))
    later = await service.apply(_change("generated-later-revoke", "revoke_access"))
    assert later.status is OutcomeStatus.COMPLETE
    await service.reconcile()
    assert await of_theirs() == (set(), set())
    assert (
        await service.check(scope=ROOM, person_id=PERSON, permit="speak")
    ).verdict is Verdict.DENIED


async def test_a_change_waits_while_an_earlier_one_about_the_same_person_cannot_finish():
    store, _statements, service, of_theirs = await _world()
    assert (await service.apply(_change("generated-grant", "grant_access"))
            ).status is OutcomeStatus.COMPLETE
    service._topology.partial = True  # so nobody can be taken off a member list
    owed = await service.apply(_change("generated-revoke", "revoke_access"))
    assert (owed.status, owed.detail) == (OutcomeStatus.INCOMPLETE, "rooms-unknown")
    assert await of_theirs() == (set(), {ROOM}), "what they could do ended at once"
    waiting = await service.apply(_change("generated-later-grant", "grant_access"))
    assert waiting.detail == "earlier-change-unfinished"
    assert await store.operation("generated-later-grant") is None


async def test_a_revoke_finished_after_its_room_is_gone_leaves_every_other_room_alone():
    store, statements, _grants, service = _service()
    await _grant_operator(
        store, statements, service, Action.MANAGE_GRANTS, resource=UNIT_ADDR)
    await _person(store, PERSON)
    payload = AccessChange(
        effect=Effect.ALLOW, subject=Identity(PERSON), actions=frozenset({Action.VIEW}))
    for number, scope in enumerate((ROOM, SPACE_ROOM)):
        granted = await service.apply(_op(
            f"generated-grant-{number}", "grant_access",
            target=Target(kind=TargetKind.SCOPE, scope=scope), payload=payload))
        assert granted.status is OutcomeStatus.COMPLETE
    service._topology.partial = True
    assert (await service.apply(_op(
        "generated-revoke", "revoke_access",
        target=Target(kind=TargetKind.SCOPE, scope=ROOM), payload=payload))
    ).status is OutcomeStatus.INCOMPLETE
    service._topology.partial = False
    service._topology.rooms.clear()
    await service.reconcile()
    held = {m.scope: m.sources for m in await store.memberships_for(PERSON)}
    assert not held[ROOM] and held[SPACE_ROOM]
