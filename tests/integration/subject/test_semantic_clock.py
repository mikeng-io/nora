"""Semantic time through the claim lifecycle and restored participation cursors."""

import asyncio
import importlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from nora.app.bridge_queue import DbSpeakingLocks, WorkRunner
from nora.app.composition_fire import build_gate
from nora.app.fire import SENT, SILENT
from nora.app.proactive_poller import ProactivePoller
from nora.app.wake_poller import WakePoller
from nora.domain.models import NormalizedMessage
from nora.engagement.slots import ConversationSlots
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.cognitive_graph_schema import (
    GRAPH_STIMULUS,
    GRAPH_STIMULUS_CLAIM,
    INTENTION,
    REGISTRY,
)
from nora.infra.sql.engine import create_async_engine
from nora.infra.sql.participation_state import SqlParticipationStateStore
from nora.infra.sql.schema import PARTICIPATION_WINDOW_STATE
from nora.memory import WakeClosed, WakeGroup, WakePolicy
from nora.memory.adapters.graph_clock import SqlDueSchedules
from nora.memory.adapters.proactive_claims import SqlProactiveClaims
from nora.memory.adapters.wake_claims import SqlWakeClaims
from nora.memory.app.graph_clock import GraphClock
from nora.obs.metrics import Metrics
from nora.subject.obtain import moving_semantic_clock
from nora.subject.sandbox import sandbox_as_of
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
    engine = create_async_engine(clean_pg_url)
    clock = SemanticClock()
    store = SqlWakeClaims(engine)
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

        class Debrief:
            async def poll(self): pass

        runner = Pass()
        poller = WakePoller(
            store, runner, Debrief(), SimpleNamespace(home_rooms=lambda: {}),
            Metrics(), clock,
            config=SimpleNamespace(tick_seconds=.1, session_timeout_seconds=100,
                quiet_seconds=0, cue_quiet_seconds=0, batch_max=10,
                max_age_seconds=3600, cooldown_seconds=100,
                max_concurrent_sessions=2, backoff_max_seconds=1000))

        await poller.poll()
        assert runner.claims == []
        clock.advance(3601)
        assert await store.groups(clock.now) != ()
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

        clock.advance(50)
        await poller.recover()
        fresh = max(await _claims(engine), key=lambda row: row["claimed"])
        assert fresh["state"] == "claimed"

        clock.advance(51)
        await poller.recover()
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
        admission = WakePolicy(0, 0, 10, 3600, 100, 2, 1000)
        group = WakeGroup("semantic-unit", "signal:g1")
        clock.advance(99)
        assert await store.claim(group, "signal:g1", clock.now, admission) is None
        rows = await _claims(engine)
        assert hanging_pass in {row["pass_id"] for row in rows}
        clock.advance(2)
        retry = await store.claim(group, "signal:g1", clock.now, admission)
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
    engine = create_async_engine(clean_pg_url)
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


async def test_participation_quiet_arm_closes_after_semantic_settle_time(
    clean_pg_url, monkeypatch,
):
    wall, clock = _moving_clock(monkeypatch)
    engine = create_async_engine(clean_pg_url)
    store = SqlBridgeStore(engine)
    cfg = SimpleNamespace(
        relevance_gate=SimpleNamespace(
            enabled=True, model="generated-gate", max_tokens=100,
            temperature=0.0, timeout_seconds=2, reasoning_effort="low",
            transcript_rows=10, shadow=False),
        participation=SimpleNamespace(
            settle_seconds=30, max_window_messages=50, cooldown_minutes=5),
    )
    try:
        wiring = build_gate(
            audit=None, cfg=cfg, doctrine_store=None, engine=engine,
            fire_path=SimpleNamespace(speak=None, post_gate_verdict=None),
            media_join=None, metrics=None, model_client_for=lambda _: object(),
            persons=None, route_model=lambda _, model: model,
            slots=ConversationSlots(maxlen=10, spawn=asyncio.create_task), clock=clock)
        trigger = wiring.participation_trigger
        assert trigger is not None
        trigger.set_close_handoff(store.close_participation_window)
        async with engine.begin() as conn:
            await store.enqueue_work(
                conn, event_id=None, kind="participation", ordinal=0,
                platform="signal", account_key="acct", conversation_id="g1", payload={})
        work = await store.claim_next(owner="semantic-test", lease_seconds=60)
        assert work is not None
        await store.mark_candidate(work.id, noted_ms=int(T0.timestamp() * 1000))
        trigger.note_candidate(work.id, NormalizedMessage(
            platform="signal", conversation_id="g1", conversation_type="group",
            sender_id="other", sender_name="Other", timestamp=int(T0.timestamp() * 1000),
            body="quiet candidate", raw={}, message_id="quiet-1"))

        wall.advance(29)
        assert await trigger.close_due_windows() == 0
        wall.advance(1)
        assert await trigger.close_due_windows() == 1
        cursor = SqlParticipationStateStore(engine)
        (room,) = await cursor.read_cursors()
        assert room.last_window_end_at == (
            int(T0.timestamp() * 1000) + 30_000)
    finally:
        await engine.dispose()


async def test_restored_participation_cooldown_uses_semantic_time(
        clean_pg_url, pg_template):
    """A cursor copied into the pre-cut sandbox — not reconstructed in the test —
    is what the fire path compares against the moving semantic clock."""
    source = create_async_engine(clean_pg_url)
    semantic_ms = int(T0.timestamp() * 1000)
    send_ms = semantic_ms + 60_000
    try:
        async with source.begin() as conn:
            await conn.execute(sa.insert(PARTICIPATION_WINDOW_STATE).values(
                platform="signal", conversation_id="g1",
                last_window_end_at=semantic_ms, last_send_at=send_ms))
        cut = datetime.now(UTC)
    finally:
        await source.dispose()

    async with sandbox_as_of(
        clean_pg_url,
        cut,
        revocation_authority_url=clean_pg_url,
        template=pg_template,
    ) as (sandbox_url, _report):
        engine = create_async_engine(sandbox_url)
        store = SqlBridgeStore(engine)
        state = SqlParticipationStateStore(engine)
        try:
            assert await state.last_send_at(platform="signal", conversation_id="g1") == send_ms

            class Participation:
                cooldown_seconds = 300
                async def admitted(self, platform, conversation_id):
                    return True, 0.9, {"verdict": "go"}
                async def shadow_verdict(self, *, platform, conversation_id, score):
                    return False

            flags = []
            async def speak(*_args, send_permitted, **_kw):
                flags.append(send_permitted)
                return SENT if send_permitted else SILENT

            slots = ConversationSlots(maxlen=10, spawn=asyncio.create_task)
            async def run_at(now_ms: int) -> None:
                async with engine.begin() as conn:
                    await store.enqueue_work(
                        conn, event_id=None, kind="participation_fire", ordinal=0,
                        platform="signal", account_key="acct", conversation_id="g1",
                        payload={"conversation_type": "group"})
                runner = WorkRunner(
                    store=store, redis=None, ingest=None, engagement=None,
                    slots=slots, db_locks=DbSpeakingLocks(store), adapters={"signal": object()},
                    metrics=None, participation=Participation(), fire_speak=speak,
                    participation_state=state,
                    domain_now_ms=lambda: now_ms)
                work = await store.claim_next(owner="semantic-test", lease_seconds=60)
                assert work is not None
                await runner._execute(work)

            await run_at(send_ms + 120_000)
            await run_at(send_ms + 420_000)
            assert flags == [False, True]
            restored = await state.last_send_at(platform="signal", conversation_id="g1")
            assert restored == send_ms + 420_000
        finally:
            await engine.dispose()
