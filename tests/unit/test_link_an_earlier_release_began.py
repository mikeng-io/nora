"""A link that a release which wrote step by step had prepared, taken up by this one."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import MappingProxyType

import pytest

from nora.domain.account_linking import LinkState
from nora.domain.managed import OperationJournalState, OutcomeStatus
from nora.people.app.link_publication import LinkPublicationService, _journal_id
from tests.unit.test_link_publication import (
    PERSON_A,
    PERSON_B,
    ROOM,
    _approved,
    _linked_world,
)


async def _left_prepared(store, links, svc) -> None:
    """A link as a release that wrote step by step left it, before the request was begun."""
    link = await links.get("synthetic-request")
    record = svc._journaled(link, await svc._plan(link))
    await store.record_operation(replace(
        record, steps=MappingProxyType({**record.steps, "publish": "pending"})))
    for person in (PERSON_A, PERSON_B):
        await store.hold_identity(person_id=person, operation_id=record.operation_id)


@pytest.mark.parametrize("resume", ["commit", "reconcile"])
async def test_a_link_left_prepared_by_an_earlier_release_is_carried_out(resume):
    store, statements, _grants, _topology, registry, links, _authority, svc = await _linked_world()
    now = datetime.now(UTC)
    await _approved(svc, links, now=now - timedelta(seconds=3))
    await _left_prepared(store, links, svc)
    assert (await links.get("synthetic-request")).state is LinkState.PENDING
    assert await store.identity_held(PERSON_A)
    recovered = LinkPublicationService(store, statements, registry, links)
    if resume == "commit":
        result = await recovered.commit("synthetic-request", now=now)
        assert result.status is OutcomeStatus.COMPLETE
    else:
        assert len(await recovered.reconcile()) == 1
    assert (await links.get("synthetic-request")).state is LinkState.COMMITTED
    assert not await store.identity_held(PERSON_A)
    assert not await store.identity_held(PERSON_B)


async def test_a_retried_commit_whose_recorded_effect_changed_is_refused():
    """An earlier release left its journal; the retry finds the former id's member lists changed
    and refuses, rather than join other things than were recorded."""
    store, *_, links, _authority, svc = await _linked_world()
    now = datetime.now(UTC)
    await _approved(svc, links, now=now - timedelta(seconds=3))
    await _left_prepared(store, links, svc)
    await store.set_membership(person_id=PERSON_B, scope=ROOM, member=True, source="sync")
    outcome = await svc.commit("synthetic-request", now=now)
    assert outcome.status is OutcomeStatus.DENIED
    assert outcome.detail == "effect-conflict"
    assert await store.canonical_person(PERSON_B) == PERSON_B


async def test_interrupted_preparation_preserves_another_operations_hold_and_remains_retryable():
    store, *_, links, _authority, svc = await _linked_world()
    now = datetime.now(UTC)
    await _approved(svc, links, now=now - timedelta(seconds=3))
    await _left_prepared(store, links, svc)
    await store.hold_identity(person_id=PERSON_A, operation_id="generated-other-owner")
    assert await svc.reconcile() == ()
    record = await store.operation(_journal_id("synthetic-request"))
    assert record.state is not OperationJournalState.COMPLETE
    assert await store.identity_held(PERSON_A)
    await store.release_identity_hold(person_id=PERSON_A, operation_id="generated-other-owner")
    assert len(await svc.reconcile()) == 1
    assert not await store.identity_held(PERSON_A)
