"""Claim each eligible room's stimuli under one reflection pass ID."""

import asyncio
import functools
from dataclasses import replace
from datetime import UTC, timedelta

import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.app.wake_rooms import hold_room
from nora.domain.graph_stimuli import GraphStimulus
from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS_CLAIM
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.memory import wire
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.memory.adapters.proactive_claims import SqlProactiveClaims
from nora.memory.domain.wake import WakeClosed, WakeGroup, WakePolicy
from tests.builders import HONG_KONG
from tests.infra.test_item_registration import _registration
from tests.infra.test_proactive_claims import DUE, claim_rows, seed_due
from tests.infra.test_retrieval_scope import AT, OTHER_ROOM, PERSON, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario

ORIGIN = f"signal:{ROOM}"
OTHER_ORIGIN = f"signal:{OTHER_ROOM}"
GROUP = WakeGroup(UNIT, None)
POLICY = WakePolicy(
    quiet_seconds=1, cue_quiet_seconds=1, batch_max=4, max_age_seconds=120,
    cooldown_seconds=0, max_concurrent_sessions=3, backoff_max_seconds=0, zone=UTC,
)


def claim_store(scenario, *, access=None, metrics=None):
    access = access or IdentityAccess.for_files(scenario.persons, scenario.policy)
    return wire.wake_claims(
        scenario.engine, access, LineagePolicy.from_policy(scenario.policy, access=access),
        hold_room=functools.partial(hold_room, scenario.policy), metrics=metrics,
    )


async def stimulus(scenario, graph_id, *, kind="new_item", room=ORIGIN, age=5, unit=UNIT):
    await scenario.item(graph_id, unit=unit)
    async with scenario.engine.begin() as conn:
        await SqlGraphStimuli.append_in(conn, GraphStimulus(
            unit, kind, graph_id, AT - timedelta(seconds=age), "fixture", room=room,
        ))


async def test_two_evaluators_claim_one_set_once(scenario):
    await stimulus(scenario, "first")
    await stimulus(scenario, "second")
    claims = await asyncio.gather(
        *(claim_store(scenario).claim(GROUP, AT, POLICY) for _ in range(2)),
        return_exceptions=True,
    )
    assert all(not isinstance(claim, BaseException) for claim in claims), claims
    [claimed] = [claim for claim in claims if claim is not None]
    rows = await claim_rows(scenario)
    assert {(row["graph_id"], row["claimant"], row["pass_id"]) for row in rows} == {
        (graph_id, "wake", claimed.pass_id) for graph_id in ("first", "second")
    }


async def test_intention_due_is_exclusive_to_proactive(scenario):
    await seed_due(scenario)
    await stimulus(scenario, "message", room=None)
    store = claim_store(scenario)
    claim = await store.claim(GROUP, DUE, POLICY)
    assert claim is not None
    assert [s.kind for s in claim.stimuli] == ["new_item"]
    proactive = SqlProactiveClaims(scenario.engine)
    [due] = await proactive.due_intentions(DUE)
    assert await proactive.claim(due, DUE) is not None
    assert {(row["kind"], row["claimant"]) for row in await claim_rows(scenario)} == {
        ("new_item", "wake"), ("intention_due", "proactive"),
    }


async def test_aggregate_crossing_only_rides_with_a_room_stimulus(scenario):
    await stimulus(scenario, "crossing", kind="aggregate_crossing", room=None)
    store = claim_store(scenario)
    assert await store.groups(AT, POLICY) == ((), 0)
    assert await store.claim(GROUP, AT, POLICY) is None
    await stimulus(scenario, "message")
    assert await store.groups(AT, POLICY) == ((GROUP,), 0)
    claim = await store.claim(GROUP, AT, POLICY)
    assert claim is not None
    assert {(row["graph_id"], row["pass_id"]) for row in await claim_rows(scenario)} == {
        ("message", claim.pass_id), ("crossing", claim.pass_id),
    }


async def test_batches_drain_oldest_eligible_stimuli_first(scenario):
    for graph_id, age in (("middle", 6), ("future", -1), ("oldest", 7), ("newest", 5)):
        await stimulus(scenario, graph_id, age=age)
    store = claim_store(scenario)
    policy = replace(POLICY, batch_max=2)
    first = await store.claim(GROUP, AT, policy)
    assert first is not None
    assert [s.graph_id for s in first.stimuli] == ["oldest", "middle"]
    await store.settle(first, WakeClosed(), AT)
    second = await store.claim(GROUP, AT, policy)
    assert second is not None
    assert [s.graph_id for s in second.stimuli] == ["newest"]
    await store.settle(second, WakeClosed(), AT)
    assert await store.groups(AT, POLICY) == ((), 0)


async def test_wake_does_not_claim_a_revoked_item_or_block_its_visible_peer(scenario):
    await stimulus(scenario, "forgotten", age=10)
    await stimulus(scenario, "visible", age=5)
    intake = SqlMemoryIntake(scenario.engine, _registration(), scenario.graph, zone=HONG_KONG)
    await intake.forget(unit=UNIT, author=PERSON, targets=("forgotten",), at=AT)

    store = claim_store(scenario)
    assert GROUP in (await store.groups(AT, POLICY))[0]
    claim = await store.claim(GROUP, AT, replace(POLICY, batch_max=1))
    assert claim is not None
    assert [row.graph_id for row in claim.stimuli] == ["visible"]
    await store.settle(claim, WakeClosed(), AT)
    remaining = await store.claim(GROUP, AT, POLICY)
    assert remaining is None or all(row.graph_id != "forgotten" for row in remaining.stimuli)


async def test_a_parked_row_is_never_reclaimed(scenario):
    await stimulus(scenario, "parked")
    store = claim_store(scenario)
    parked = await store.claim(GROUP, AT, POLICY)
    assert parked is not None
    table = GRAPH_STIMULUS_CLAIM
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(table).where(table.c.pass_id == parked.pass_id)
                           .values(state="parked", settled=AT, attempts=3))
    await stimulus(scenario, "fresh")
    fresh = await store.claim(GROUP, AT, POLICY)
    assert fresh is not None
    assert [s.graph_id for s in fresh.stimuli] == ["fresh"]


async def test_one_wake_claims_every_room_of_the_unit(scenario):
    from tests.infra.test_wake_pass import tick, worker

    await stimulus(scenario, "first", age=9)
    await stimulus(scenario, "second", room=OTHER_ORIGIN, age=8)
    await stimulus(scenario, "crossing", kind="aggregate_crossing", room=None, age=7)
    await stimulus(scenario, "roomless", room=None, age=6)
    await stimulus(scenario, "later", age=5)
    # Four can start the wake, so the crossing waits for the next one.
    expected = ("first", "second", "roomless", "later")
    poller, (runner, _) = worker(scenario, {expected: WakeClosed()}, batch_max=4)
    await tick(poller)
    [claim] = runner.seen
    assert tuple(s.graph_id for s in claim.stimuli) == expected
    rows = await claim_rows(scenario)
    assert {(row["graph_id"], row["pass_id"]) for row in rows} == {
        (key, claim.pass_id) for key in expected
    }


async def test_a_direct_room_wakes_apart(scenario):
    from tests.infra.test_retrieval_scope import DM
    from tests.infra.test_wake_pass import tick, worker

    await stimulus(scenario, "direct-bare", room=DM, age=9)
    await stimulus(scenario, "direct-qualified", room=f"signal:{DM}", age=8)
    await stimulus(scenario, "ordinary", age=7)
    await stimulus(scenario, "crossing", kind="aggregate_crossing", room=None, age=6)
    expected = (("direct-bare", "direct-qualified"), ("ordinary", "crossing"))
    poller, (runner, _) = worker(scenario, {batch: WakeClosed() for batch in expected})
    await tick(poller)
    await tick(poller)
    assert tuple(tuple(s.graph_id for s in claim.stimuli) for claim in runner.seen) == expected


async def test_an_unplaced_room_never_joins_a_unit_wake(scenario):
    from tests.infra.test_wake_pass import tick, worker

    await stimulus(scenario, "unknown", room="signal:unplaced-fixture", age=9)
    await stimulus(scenario, "known", age=8)
    poller, (runner, metrics) = worker(scenario, {("known",): WakeClosed()})
    await tick(poller)
    [claim] = runner.seen
    assert [s.graph_id for s in claim.stimuli] == ["known"]
    assert metrics.get("nora_errors_total", stage="wake_unplaced_room") == 1
