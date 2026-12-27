"""Claim and recover due work through the durable Postgres queue."""

import asyncio
from dataclasses import replace
from datetime import timedelta
from itertools import pairwise

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.app.loop_nudges import LoopNudges
from nora.app.proactive_poller import ProactiveLanding, ProactivePoller
from nora.domain.lineage import ROW, Lineage, message
from nora.engagement.slots import ConversationSlots
from nora.infra.sql.cognitive_graph_schema import (
    GRAPH_STIMULUS,
    GRAPH_STIMULUS_CLAIM,
    NORA_ACT,
)
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.memory import Act, ActAuthority, ActEnvelope, Outcome
from nora.memory.adapters.proactive_claims import SqlProactiveClaims
from nora.memory.domain.acts import ActIdentity
from tests.fakes import SinkSender
from tests.infra.test_pass_leftovers import CONTEXT, wiring
from tests.infra.test_retrieval_scope import AT, OTHER_ROOM, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_situation_staleness import intention
from tests.integration.snapshot_rows import REVISE, ROWS

DUE = AT + timedelta(minutes=2)
BOUND = 30.0


#: What a plan of no room carries that was made in the room `OTHER` is in.
HEARD = Lineage.of({ROW: (message(f"signal:{OTHER_ROOM}"),)}).to_json()


async def seed_due(scenario, graph_id="scheduled", **fields):
    values = {"origin_room": f"signal:{ROOM}", "delivery_mode": "choose_moment", "trigger": {
        "kind": "time", "at": DUE.isoformat(), "zone": "UTC",
    }, **({"lineage": HEARD} if fields.get("origin_room", ROOM) is None else {}), **fields}
    await intention(scenario, graph_id, **values)
    await publish_due(scenario, graph_id)
    return graph_id


async def publish_due(scenario, graph_id, at=DUE):
    from nora.domain.graph_stimuli import GraphStimulus

    async with scenario.engine.begin() as conn:
        await SqlGraphStimuli.append_in(conn, GraphStimulus(
            UNIT, "intention_due", graph_id, at, "clock", occurrence=at.isoformat(),
        ))


async def claim_rows(scenario):
    async with scenario.engine.connect() as conn:
        return (await conn.execute(sa.select(GRAPH_STIMULUS_CLAIM))).mappings().all()


def slots():
    return ConversationSlots(maxlen=2, spawn=asyncio.create_task)


class Delivery:
    def __init__(self, store, acts, *, fails_first=0, clock=lambda: DUE):
        self.store = store
        self.clock = clock
        self.acts = ActEnvelope(acts)
        self.fails_first = fails_first
        self.seen = []
        self.sender = SinkSender()

    async def run(self, claim, target):
        assert target.conversation_id == ROOM
        self.seen.append(claim.pass_id)
        try:
            if len(self.seen) <= self.fails_first:
                raise RuntimeError("generated failure before delivery")
            context = replace(CONTEXT, pass_id=claim.pass_id, occasion="proactive")
            authority = ActAuthority(UNIT, intention=claim.due.intention, room=context.room,
                                     pass_context=context)
            act = Act(ActIdentity("platform.reply", claim.pass_id, 0), "delivery",
                      f"signal:{ROOM}", authority, "unknown", fulfils=True)
            await self.acts.perform(
                act, lambda: self.sender.send(target, "Generated reply"),
                lambda result: Outcome("done" if result.ok else "failed"),
            )
        finally:
            await self.store.settle(claim, self.clock())


class _Nudges(LoopNudges):
    """Keeps the times asked for."""

    def __init__(self):
        super().__init__()
        self.sent = []

    def send(self, kind, key, at=None):
        self.sent.append(at)


def poller(scenario, store, delivery, room_slots, **settings):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    return ProactivePoller(store, room_slots, ProactiveLanding(scenario.policy, access, {"signal"}),
                           delivery, delivery.clock, tick_seconds=1, timeout_seconds=BOUND,
                           **settings)


async def test_two_pollers_claim_one_occurrence_once(scenario):
    await seed_due(scenario)
    together = asyncio.Barrier(2)

    class RacingClaims(SqlProactiveClaims):
        async def claim(self, due, now):
            await together.wait()
            return await super().claim(due, now)

    store = RacingClaims(scenario.engine)
    _, acts = wiring(scenario)
    first, second = (Delivery(store, acts) for _ in range(2))
    await asyncio.gather(*(poller(scenario, store, turn, slots()).poll()
                           for turn in (first, second)))
    assert len(first.seen + second.seen) == 1
    assert first.sender.texts + second.sender.texts == ["Generated reply"]
    [row] = await claim_rows(scenario)
    assert row["state"] == "closed"


async def test_a_held_room_and_a_locked_stimulus_both_defer_the_claim(scenario):
    await seed_due(scenario)
    store = SqlProactiveClaims(scenario.engine)
    _, acts = wiring(scenario)
    room_slots = slots()
    key = ("signal", ROOM)
    room_slots.acquire(key)
    worker = poller(scenario, store, Delivery(store, acts), room_slots)
    await worker.poll()
    assert await claim_rows(scenario) == []
    await room_slots.release_and_dispatch(key)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.select(GRAPH_STIMULUS).with_for_update())
        await worker.poll()
    assert await claim_rows(scenario) == []
    await worker.poll()
    assert len(await claim_rows(scenario)) == 1


async def test_a_stimulus_for_an_ended_intention_cannot_be_claimed(scenario):
    await seed_due(scenario, state="ended", ending="dropped", ended_at=DUE)
    store = SqlProactiveClaims(scenario.engine)
    assert await store.due_intentions(DUE) == ()


async def test_a_due_intention_delivers_once_and_closes_only_on_a_reply_outcome(scenario):
    await seed_due(scenario)
    store = SqlProactiveClaims(scenario.engine)
    _, acts = wiring(scenario)
    now = DUE
    delivery = Delivery(store, acts, fails_first=1, clock=lambda: now)
    worker = poller(scenario, store, delivery, slots())
    await worker.poll()
    [failed] = await claim_rows(scenario)
    assert failed["state"] == "released" and delivery.sender.sent == []
    now += timedelta(minutes=1)
    await worker.poll()
    [closed] = await claim_rows(scenario)
    assert closed["state"] == "closed" and closed["pass_id"] != failed["pass_id"]
    assert delivery.sender.texts == ["Generated reply"]
    await worker.poll()
    assert delivery.seen == [failed["pass_id"], closed["pass_id"]]
    async with scenario.engine.connect() as conn:
        assert list(await conn.scalars(sa.select(NORA_ACT.c.trigger_id))) == [closed["pass_id"]]


#: Minutes after it was due at which a reminder that keeps failing is tried.
TRIES = (0, 1, 3, 7, 15, 31, 63, 127, 255, 511)


@pytest.mark.parametrize("outage_ends", [True, False], ids=["back for the last try", "never back"])
async def test_a_failing_reminder_rests_twice_as_long_each_time_and_is_parked_at_the_tenth(
    scenario, outage_ends,
):
    await seed_due(scenario)
    store = SqlProactiveClaims(scenario.engine)
    _, acts = wiring(scenario)
    now, nudges = DUE, _Nudges()
    delivery = Delivery(store, acts, fails_first=9 if outage_ends else 99, clock=lambda: now)
    worker = poller(scenario, store, delivery, slots(), nudges=nudges)
    for tried, (minute, following) in enumerate(pairwise(TRIES), 1):
        now = DUE + timedelta(minutes=minute)
        await worker.look(UNIT)
        assert len(delivery.seen) == tried
        free = DUE + timedelta(minutes=following)
        assert await worker.left(UNIT) == nudges.sent[-1] == free
        now = free - timedelta(seconds=1)
        # A process that has tried nothing yet leaves it at rest too, and names the same time.
        another = poller(scenario, store, delivery, slots())
        await another.look(UNIT)
        assert len(delivery.seen) == tried and await another.left(UNIT) == free
    now = DUE + timedelta(minutes=TRIES[-1])
    await worker.look(UNIT)
    [claim] = await claim_rows(scenario)
    assert (claim["state"], claim["attempts"]) == (("closed", 9) if outage_ends else ("parked", 10))
    assert delivery.sender.texts == (["Generated reply"] if outage_ends else [])
    assert await worker.left(UNIT) is None
    now += timedelta(days=30)
    await worker.look(UNIT)
    assert len(delivery.seen) == len(TRIES)


async def test_one_occurrence_at_rest_holds_up_no_other(scenario):
    await seed_due(scenario)
    store = SqlProactiveClaims(scenario.engine)
    _, acts = wiring(scenario)
    delivery = Delivery(store, acts, fails_first=1)
    worker = poller(scenario, store, delivery, slots())
    await worker.look(UNIT)
    await publish_due(scenario, "scheduled", DUE - timedelta(seconds=1))
    await worker.look(UNIT)
    assert sorted((row["state"], row["attempts"]) for row in await claim_rows(scenario)) == [
        ("closed", 0), ("released", 1)]


async def test_a_pass_that_has_a_reminder_is_waited_for_until_its_bound(scenario):
    await seed_due(scenario)
    store = SqlProactiveClaims(scenario.engine)
    [due] = await store.due_intentions(DUE)
    assert await store.claim(due, DUE) is not None
    worker = poller(scenario, store, Delivery(store, None), slots())
    assert await worker.left(UNIT) == DUE + timedelta(seconds=BOUND)


async def test_restart_releases_stale_claims_and_rejects_the_old_act_identity(scenario):
    await seed_due(scenario)
    store = SqlProactiveClaims(scenario.engine)
    [due] = await store.due_intentions(DUE)
    claim = await store.claim(due, DUE)
    assert claim is not None
    bound = timedelta(seconds=BOUND)
    await store.recover(DUE + bound / 2, bound)
    assert await store.due_intentions(DUE + bound / 2) == ()
    await store.recover(DUE + bound, bound)
    [recovered] = await claim_rows(scenario)
    assert recovered["state"] == "released"
    _, acts = wiring(scenario)
    context = replace(CONTEXT, pass_id=claim.pass_id, occasion="proactive")
    act = Act(ActIdentity("platform.reply", claim.pass_id, 0), "delivery",
              f"signal:{ROOM}", ActAuthority(UNIT, intention=due.intention, room=context.room,
                                             pass_context=context), "unknown")
    assert not await acts.reserve(act)


def test_the_snapshot_fixture_covers_the_claim_key():
    name = "graph_stimulus_claim"
    table = GRAPH_STIMULUS_CLAIM
    assert set(table.primary_key.columns.keys()) <= ROWS[name](1).keys()
    assert REVISE[name][0] in table.c
