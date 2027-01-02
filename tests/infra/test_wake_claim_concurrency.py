"""A claim beside other connections: a trigger that vanishes, and a claim that is cancelled."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS
from nora.memory.adapters import wake_claims
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.memory.domain.wake import SourceWakeRule
from nora.obs.metrics import Metrics
from tests.builders import HONG_KONG
from tests.infra.test_item_registration import _registration
from tests.infra.test_proactive_claims import claim_rows
from tests.infra.test_retrieval_scope import AT, PERSON, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_source_wake_triggers import GAME, arrive
from tests.infra.test_wake_claims import GROUP, POLICY, claim_store

RIDES = replace(POLICY, batch_max=2, source_rules={
    GAME: SourceWakeRule("ride_along"), "messages": SourceWakeRule(),
    "social_item": SourceWakeRule("ordinary"),
})
LOCK_KEYS = (f"wake:unit:{UNIT}", "wake:global")


@asynccontextmanager
async def locked(scenario, graph_id):
    """A second connection holding one stimulus row."""
    s = GRAPH_STIMULUS.c
    async with scenario.engine.begin() as other:
        held = await other.execute(
            sa.select(s.graph_id).where(s.graph_id == graph_id).with_for_update())
        assert held.scalar_one() == graph_id
        yield


async def test_a_trigger_locked_elsewhere_never_admits_the_ride_alongs_beside_it(scenario):
    await arrive(scenario, "game", GAME)
    await arrive(scenario, "chat", "messages")
    store = claim_store(scenario)
    store._metrics = Metrics()
    async with locked(scenario, "chat"):
        assert await store.claim(GROUP, AT, RIDES) is None
        # Nothing was claimed, so nothing can be charged to the missing trigger's rule.
        assert await claim_rows(scenario) == []
    claim = await store.claim(GROUP, AT, RIDES)
    assert {s.graph_id for s in claim.stimuli} == {"game", "chat"}
    assert claim.trigger_rule == "messages"


async def test_a_trigger_revoked_between_the_read_and_the_lock_is_never_charged(
    scenario, monkeypatch,
):
    await arrive(scenario, "game", GAME)
    await arrive(scenario, "chat", "messages")
    read, raced = wake_claims.spent_triggers, []

    async def revoke_after_the_read(*args):
        if not raced:
            raced.append(True)
            intake = SqlMemoryIntake(scenario.engine, _registration(), scenario.graph,
                                     zone=HONG_KONG)
            await intake.forget(unit=UNIT, author=PERSON, targets=("chat",), at=AT)
        return await read(*args)

    monkeypatch.setattr(wake_claims, "spent_triggers", revoke_after_the_read)
    async with asyncio.timeout(20):
        assert await claim_store(scenario).claim(GROUP, AT, RIDES) is None
    assert raced and await claim_rows(scenario) == []


async def test_a_vanished_trigger_gives_way_to_the_next_group_and_its_own_rule(scenario):
    """The chat would have started it and filled the batch; the post starts its own wake."""
    for graph_id, source, age in (
        ("chat", "messages", 30), ("post", "social_item", 20), ("game", GAME, 10),
    ):
        await arrive(scenario, graph_id, source, at=AT - timedelta(seconds=age))
    async with locked(scenario, "chat"):
        claim = await claim_store(scenario).claim(GROUP, AT, RIDES)
    assert claim.trigger_rule == "social_item"
    assert [s.graph_id for s in claim.stimuli] == ["post", "game"]
    assert {(row["graph_id"], row["trigger_rule"]) for row in await claim_rows(scenario)} == {
        ("post", "social_item"), ("game", "social_item"),
    }


async def _lock_is_free(scenario, key):
    async with scenario.engine.begin() as conn:
        return await conn.scalar(sa.select(sa.func.pg_try_advisory_xact_lock(
            sa.func.hashtextextended(key, 0),
        )))


async def _waiting_on_a_lock(scenario):
    async with asyncio.timeout(20), scenario.engine.connect() as conn:
        while not await conn.scalar(sa.text(  # noqa: ASYNC110 - the state is in Postgres
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted "
            "AND database = (SELECT oid FROM pg_database WHERE datname = current_database())",
        )):
            await asyncio.sleep(0.01)


@pytest.mark.parametrize("work", ["claim", "forecast"])
async def test_a_cancelled_claim_or_forecast_leaves_no_lock_and_no_connection(scenario, work):
    await arrive(scenario, "chat", "messages")
    store, pool = claim_store(scenario), scenario.engine.pool

    def start():
        if work == "claim":
            return store.claim(GROUP, AT, RIDES)
        return store.next_window_step(UNIT, AT, AT + timedelta(days=1), RIDES)

    async with scenario.engine.begin() as other:
        await other.execute(sa.select(sa.func.pg_advisory_xact_lock(
            sa.func.hashtextextended("wake:global", 0),
        )))
        task = asyncio.create_task(start())
        await _waiting_on_a_lock(scenario)
        # It holds the unit's lock while it waits for the global one.
        assert not await _lock_is_free(scenario, LOCK_KEYS[0])
        task.cancel()
        async with asyncio.timeout(5):
            with pytest.raises(asyncio.CancelledError):
                await task
            assert await _lock_is_free(scenario, LOCK_KEYS[0])
        assert pool.checkedout() == 1  # only the holder
    assert pool.checkedout() == 0
    assert all([await _lock_is_free(scenario, key) for key in LOCK_KEYS])
    assert await claim_rows(scenario) == []
    assert await start() is not None
