"""Semantic time through the claim lifecycle."""

import asyncio
import importlib
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.app.proactive_poller import ProactivePoller
from nora.app.wake_poller import WakePoller, wake_policy
from nora.config import CognitionConfig
from nora.engagement.slots import ConversationSlots
from nora.infra.sql.cognitive_graph_schema import (
    GRAPH_STIMULUS,
    GRAPH_STIMULUS_CLAIM,
    INTENTION,
    REGISTRY,
)
from nora.infra.sql.engine import create_async_engine
from nora.infra.sql.item_registration import serve_every_unit
from nora.memory import WakeClosed, WakeGroup, WakePolicy, wire
from nora.memory.adapters.graph_clock import SqlDueSchedules
from nora.memory.adapters.proactive_claims import SqlProactiveClaims
from nora.memory.app.graph_clock import GraphClock
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.policy import Conversation, Policy
from nora.subject.obtain import moving_semantic_clock
from tests.fakes import FakeClock

pytestmark = pytest.mark.integration

T0 = datetime(2020, 1, 1, tzinfo=UTC)


class SemanticClock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


async def _registry(conn, graph_id: str, *, unit="semantic-unit", kind="entity") -> None:
    await conn.execute(sa.insert(REGISTRY).values(
        id=graph_id, unit=unit, kind=kind))


async def _stimulus(conn, graph_id: str, eligible: datetime, *, kind="new_item",
                    unit="semantic-unit", room="signal:g1", occurrence="") -> None:
    await conn.execute(sa.insert(GRAPH_STIMULUS).values(
        unit=unit, kind=kind, graph_id=graph_id, eligible_at=eligible,
        source="generated", room=room, occurrence=occurrence))


async def _claims(engine):
    async with engine.connect() as conn:
        return (await conn.execute(sa.select(GRAPH_STIMULUS_CLAIM))).mappings().all()


async def test_wake_lifecycle_uses_semantic_time(clean_pg_url, tmp_path):
    engine = serve_every_unit(create_async_engine(clean_pg_url))
    clock = SemanticClock()
    room = Conversation(
        "signal", frozenset({"g1"}), frozenset(), primary_id="g1", unit="semantic-unit",
    )
    policy = Policy((room,), _by_id={("signal", "g1"): room})
    access = IdentityAccess.for_files(Persons({}, {}), policy)
    store = wire.wake_claims(engine, access, LineagePolicy.from_policy(policy, access=access))
    first_eligible = T0 + timedelta(hours=1)
    try:
        async with engine.begin() as conn:
            await _registry(conn, "e1")
            await _stimulus(conn, "e1", first_eligible)

        class Pass:
            def __init__(self): self.claims = []
            async def run(self, claim):
                self.claims.append(claim)
                return WakeClosed()

        runner = Pass()
        config = CognitionConfig(tick_seconds=.1, session_timeout_seconds=100,
            quiet_seconds=0, cue_quiet_seconds=0, batch_max=10,
            max_age_seconds=3600, cooldown_seconds=100,
            max_concurrent_sessions=2, backoff_max_seconds=1000,
            batch_min=1, sweep_seconds=86_400)
        poller = WakePoller(store, runner, Metrics(), clock, config=config)

        await poller.poll()
        assert runner.claims == []
        clock.advance(3601)
        assert (await store.groups(clock.now, wake_policy(config)))[0]
        await poller.poll()
        await poller.drain()
        assert len(runner.claims) == 1
        rows = await _claims(engine)
        assert len(rows) == 1
        assert rows[0]["claimed"] == clock.now
        assert rows[0]["settled"] == clock.now
        assert rows[0]["state"] == "closed"

        async with engine.begin() as conn:
            await _registry(conn, "e2")
            await _stimulus(conn, "e2", clock.now)

        gate = asyncio.Event()

        class Hanging:
            async def run(self, claim):
                await gate.wait()
                return WakeClosed()

        poller._runner = Hanging()
        clock.advance(101)  # past the first wake's semantic cooldown
        await poller.poll()
        rows = await _claims(engine)
        latest = max(rows, key=lambda row: row["claimed"])
        assert latest["state"] == "claimed"
        assert latest["claimed"] == clock.now
        claimed_at = latest["claimed"]
        hanging_pass = latest["pass_id"]

        # Recovery belongs to a process that is not running the pass: the poller that runs
        # it never releases it, or a moved semantic clock would let a second pass claim it.
        restarted = WakePoller(store, Hanging(), Metrics(), clock, config=config)
        clock.advance(50)
        await restarted.recover()
        fresh = max(await _claims(engine), key=lambda row: row["claimed"])
        assert fresh["state"] == "claimed"

        clock.advance(51)
        await poller.recover()
        assert max(await _claims(engine), key=lambda row: row["claimed"])["state"] == "claimed"
        await restarted.recover()
        recovered = max(await _claims(engine), key=lambda row: row["claimed"])
        recovered_at = clock.now
        assert recovered["state"] == "released"
        assert recovered["settled"] == recovered_at
        assert recovered["claimed"] == claimed_at
        gate.set()
        await poller.drain()

        async with engine.begin() as conn:
            await _registry(conn, "e3")
            await _stimulus(conn, "e3", clock.now)
        admission = WakePolicy(0, 0, 10, 3600, 100, 2, 1000, zone=UTC)
        group = WakeGroup("semantic-unit", None)
        clock.advance(99)
        assert await store.claim(group, clock.now, admission) is None
        rows = await _claims(engine)
        assert hanging_pass in {row["pass_id"] for row in rows}
        clock.advance(2)
        retry = await store.claim(group, clock.now, admission)
        assert retry is not None
        rows = await _claims(engine)
        retried = [row for row in rows if row["pass_id"] == retry.pass_id]
        assert len(retried) == 2
        assert {row["graph_id"] for row in retried} == {"e2", "e3"}
        assert all(row["claimed"] == clock.now for row in retried)
        assert hanging_pass not in {row["pass_id"] for row in rows}
    finally:
        await engine.dispose()


async def test_proactive_lifecycle_uses_semantic_time(clean_pg_url, monkeypatch):
    engine = serve_every_unit(create_async_engine(clean_pg_url))
    wall, clock = _moving_clock(monkeypatch)
    store = SqlProactiveClaims(engine)
    try:
        async with engine.begin() as conn:
            await _registry(conn, "i1", kind="intention")
            await conn.execute(sa.insert(INTENTION).values(
                id="i1", kind="intention", basis="committed", unit="semantic-unit",
                exposure="internal", writer="generated", state="open", owner="nora",
                owed_to="person:generated", form="achieve",
                done_when_form="act_event", done_when={"act_id": "generated-act"},
                delivery_mode="choose_moment",
                trigger={"kind": "time", "at": (T0 + timedelta(hours=1)).isoformat(),
                         "zone": "UTC"}))

        class Landing:
            async def resolve(self, due): return None

        class Pass:
            def __init__(self): self.claims = []
            async def retry_pending(self, unit, target): pass
            async def run(self, claim, target): self.claims.append(claim)

        proactive = Pass()
        poller = ProactivePoller(
            store, ConversationSlots(maxlen=10, spawn=asyncio.create_task), Landing(),
            proactive, clock, tick_seconds=.1, timeout_seconds=100)

        graph_clock = GraphClock(SqlDueSchedules(engine), clock)
        await graph_clock.run_once()
        await poller.poll()
        assert proactive.claims == []
        async with engine.connect() as conn:
            assert (await conn.execute(sa.select(GRAPH_STIMULUS))).all() == []
        wall.advance(3601)
        await graph_clock.run_once()
        async with engine.connect() as conn:
            assert len((await conn.execute(sa.select(GRAPH_STIMULUS))).all()) == 1
        await poller.poll()
        assert len(proactive.claims) == 1
        rows = await _claims(engine)
        assert len(rows) == 1
        assert rows[0]["claimed"] == clock()
        assert rows[0]["state"] == "claimed"

        wall.advance(50)
        await poller.poll(intention="other-intention")
        assert (await _claims(engine))[0]["state"] == "claimed"
        wall.advance(51)
        await poller.poll(intention="other-intention")
        row = (await _claims(engine))[0]
        assert row["state"] == "released"
        assert row["settled"] == clock()
    finally:
        await engine.dispose()


def _moving_clock(monkeypatch):
    elapsed = FakeClock(0.0)
    obtain_mod = importlib.import_module("nora.subject.obtain")
    monkeypatch.setattr(obtain_mod, "monotonic", elapsed)
    return elapsed, moving_semantic_clock(T0)
