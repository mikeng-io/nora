"""Shared contract for the `BindingStore`'s observation marks, over the stores of
`test_binding_store_contract`: one mark for each source, collection and scope."""

from __future__ import annotations

from nora.domain.managed import OutcomeStatus, SourceObservation
from nora.domain.management import Scope, ScopeKind
from tests.contract.test_binding_store_contract import ROOM, _Store, store

__all__ = ["store"]


def _observation(
    observed_ms: int, *, service: str = "generated-bridge",
    collection: str = "generated-guild", scope: Scope = ROOM,
    operation_id: str = "generated-op", effect: str = "generated-effect",
    unnamed: int | None = None, platform: str | None = None,
) -> SourceObservation:
    return SourceObservation(
        service=service, collection=collection, scope=scope, observed_ms=observed_ms,
        operation_id=operation_id, effect=effect, unnamed=unnamed,
        platform=platform)


async def test_an_observation_mark_round_trips_per_source(store: _Store):
    """Absent before the first write; the newest accepted instant answers
    back with its operation and effect identity intact."""
    assert await store.observation_for(
        service="generated-bridge", collection="generated-guild",
        scope=ROOM) is None
    outcome = await store.record_observation(_observation(1_700_000_000_000))
    assert outcome.status is OutcomeStatus.COMPLETE
    mark = await store.observation_for(
        service="generated-bridge", collection="generated-guild",
        scope=ROOM)
    assert mark == _observation(1_700_000_000_000)


async def test_observation_marks_are_isolated_by_service_collection_scope(store: _Store):
    """Each exact (service, collection, scope kind, scope id) keeps its own
    mark — nothing bleeds across a neighbour's ordering."""
    other_room = Scope(ScopeKind.ROOM, "signal/conv-2")
    unit = Scope(ScopeKind.UNIT, "unit-a")
    await store.record_observation(_observation(2_000))
    await store.record_observation(_observation(
        1_000, collection="generated-guild-two"))
    await store.record_observation(_observation(
        3_000, service="generated-other"))
    await store.record_observation(_observation(4_000, scope=other_room))
    await store.record_observation(_observation(5_000, scope=unit))
    marks = {
        key: (await store.observation_for(
            service=key[0], collection=key[1], scope=key[2])).observed_ms
        for key in (
            ("generated-bridge", "generated-guild", ROOM),
            ("generated-bridge", "generated-guild-two", ROOM),
            ("generated-other", "generated-guild", ROOM),
            ("generated-bridge", "generated-guild", other_room),
            ("generated-bridge", "generated-guild", unit),
        )
    }
    assert marks == {
        ("generated-bridge", "generated-guild", ROOM): 2_000,
        ("generated-bridge", "generated-guild-two", ROOM): 1_000,
        ("generated-other", "generated-guild", ROOM): 3_000,
        ("generated-bridge", "generated-guild", other_room): 4_000,
        ("generated-bridge", "generated-guild", unit): 5_000,
    }


async def test_recording_an_observation_replaces_the_mark_whole(store: _Store):
    """An upsert replaces the instant, operation and effect together."""
    await store.record_observation(_observation(1_000, effect="first"))
    await store.record_observation(_observation(
        2_000, operation_id="generated-op-2", effect="second"))
    mark = await store.observation_for(
        service="generated-bridge", collection="generated-guild",
        scope=ROOM)
    assert mark == _observation(
        2_000, operation_id="generated-op-2", effect="second")


async def test_every_mark_is_told_with_its_count_and_platform(store: _Store):
    assert await store.member_list_marks() == ()
    told = {(collection, scope): _observation(
        1_000, collection=collection, scope=scope, unnamed=unnamed, platform=platform)
        for collection, scope, unnamed, platform in (
            ("one", ROOM, 0, "signal"), ("one", Scope(ScopeKind.UNIT, "unit-a"), 2, None),
            ("two", ROOM, None, "discord"))}
    for mark in told.values():
        await store.record_observation(mark)
    assert {(m.collection, m.scope): m for m in await store.member_list_marks()} == told
    later = _observation(2_000, collection="two", unnamed=0, platform="telegram")
    await store.record_observation(later)
    assert later in await store.member_list_marks()
