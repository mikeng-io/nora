"""Two Nora processes on one Postgres share each room's one speaking slot.

Each `ConversationSlots` over its own engine stands for one process. A hold running out is time
passing on Postgres's clock: `_age` moves its expiry into the past instead of sleeping for it.
No lease here is short, since a busy machine lets a short one run out; `often` renews a long one
every 0.05 s. One case runs the holder as a real OS process and kills it.
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.app.bridge_queue import WorkRunner
from nora.app.composition_fire import _tell_about_lost_jobs
from nora.app.compute_poller import ComputeJobPoller
from nora.app.link_notices import DirectNotices
from nora.app.proactive_poller import ProactivePoller
from nora.domain.identity import Identifier
from nora.domain.lineage import Lineage
from nora.domain.managed import AccountState, ManagedAccount
from nora.domain.models import ConversationTarget
from nora.domain.ports import SendResult
from nora.domain.room_hold import CURRENT_HOLD, HoldLost
from nora.engagement import slots
from nora.engagement.slots import ConversationSlots
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.room_holds import SqlRoomHolds
from nora.memory import DueIntention
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.policy import permissive_policy
from tests.fakes import ANYBODY, SinkSender
from tests.infra.test_compute_job_ownership import _job, _store, _succeeded
from tests.test_guards_deliverer import _deliverer
from tests.test_guards_deliverer import doctrine as doctrine
from tests.test_guards_deliverer import store as store
from tests.test_relay import DISCORD_ROOM, MILES, SIGNAL_ROOM, _policy, _relay, _send
from tests.unit.test_engagement_pipeline import (
    ScriptedRunner,
    _build_pipeline,
    _drain,
    _reply_turns,
    _request,
)

ROOM = ("signal", "g1")
NAME = "signal:g1"
DIRECT = ("signal", "b0000001-0000-4000-8000-000000000001")
NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
ROOT = Path(__file__).resolve().parents[2]
LEASE = 60.0


@pytest.fixture
def often(monkeypatch):
    """Every hold is renewed each 0.05 s, however long its lease."""
    monkeypatch.setattr(slots, "_RENEWALS", LEASE / 0.05)


@pytest.fixture
async def processes(clean_pg_url):
    """A factory of processes' slots, each over its own engine, disposed after the test."""
    engines = []

    def process(*, kind: type = SqlRoomHolds) -> ConversationSlots:
        engine = create_sql_engine(clean_pg_url)
        engines.append(engine)
        return ConversationSlots(
            maxlen=4, spawn=asyncio.ensure_future, holds=kind(engine, seconds=LEASE))

    yield process
    for engine in engines:
        await engine.dispose()


async def _sql(url: str, statement: str, **params) -> list:
    engine = create_sql_engine(url)
    try:
        async with engine.begin() as conn:
            result = await conn.execute(sa.text(statement), params)
            return list(result.all()) if result.returns_rows else []
    finally:
        await engine.dispose()


async def _age(url: str, room: str = NAME) -> None:
    """The room's hold runs out: its expiry moves past Postgres's now."""
    await _sql(url, "UPDATE room_hold SET held_until = now() - interval '1 second'"
                    " WHERE room = :room", room=room)


async def _row(url: str, room: str = NAME) -> tuple | None:
    rows = await _sql(url, "SELECT holder, held_until FROM room_hold WHERE room = :room",
                      room=room)
    return tuple(rows[0]) if rows else None


async def _until(check, *, seconds: float = 10.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while not await check():
        assert loop.time() < deadline, "condition not reached in time"
        await asyncio.sleep(0.01)


class _Reparks:
    """The bridge store's repark, recorded."""

    def __init__(self) -> None:
        self.reparked: list[tuple[int, str | None]] = []

    async def repark_work(self, work_id, *, generation, seconds, waiting_for) -> None:
        self.reparked.append((work_id, waiting_for))

    def __getattr__(self, name):
        raise AssertionError(f"the turn ran past its refusal, into the store's {name}")


class _Breaks(SqlRoomHolds):
    """The shared store; once `broken`, every read and write fails as a dropped database's."""

    broken = False

    def _check(self) -> None:
        if self.broken:
            raise sa.exc.OperationalError("SELECT 1", {}, ConnectionResetError("gone"))

    async def take(self, room, holder, *, replaces=None):
        self._check()
        return await super().take(room, holder, replaces=replaces)

    async def renew(self, room, holder):
        self._check()
        return await super().renew(room, holder)

    async def held(self, room):
        self._check()
        return await super().held(room)


async def test_while_one_process_holds_a_room_every_speaking_path_in_another_is_refused(
    clean_pg_url, processes,
):
    a, b = processes(), processes()
    job = _job()
    rooms = [ROOM, DIRECT, ("signal", SIGNAL_ROOM), (job.platform, job.conversation_id)]
    for key in rooms:
        assert await a.try_acquire(key) is not None

    # Called, durable: the worker reparks the turn as it does for a busy room.
    store = _Reparks()
    runner = WorkRunner(store=store, redis=None, ingest=None, engagement=None, slots=b,
                        adapters={})
    turn = SimpleNamespace(id=7, generation=1, kind="turn", platform="signal",
                           conversation_id="g1", event_id="e", payload={}, attempts=0)
    await runner._dispatch(turn, ROOM)
    assert store.reparked == [(7, "speaking_slot_busy")]

    # Called and room command, direct: each waits within its bound, then is dropped unsaid.
    model = ScriptedRunner(_reply_turns())
    pipeline, metrics, _, background = _build_pipeline(runner=model, timeout_seconds=0.2)
    pipeline._slots = b
    for occasion in ("tag", "room_command"):
        await pipeline.run(replace(_request(tag_id=f"direct-{occasion}"), occasion=occasion))
    await _drain(background)
    assert model.calls == []
    assert metrics.get("nora_tags_dropped_total", reason="room_held") == 2
    assert not b.held(ROOM)

    # Proactive: the due intention is left unclaimed.
    claims: list = []

    class _Claims:
        async def claim(self, due, now):
            claims.append(due)

    class _Lands:
        async def resolve(self, due):
            return ConversationTarget("signal", "g1", "group")

    poller = ProactivePoller(_Claims(), b, _Lands(), SimpleNamespace(), lambda: NOW,
                             tick_seconds=1.0, timeout_seconds=1.0)
    await poller._process(DueIntention("unit", "i", "o", NOW, NAME, "person-1"))
    assert claims == []

    # Job delivery: deferred, the row left pending.
    jobs = _store(clean_pg_url, "b")
    spoken: list = []

    async def speak(occasion):
        spoken.append(occasion)
        return "sent"

    try:
        await jobs.create(job)
        delivery = ComputeJobPoller(
            sending=ANYBODY, policy=permissive_policy(), store=jobs, speak=speak, backends={
                "subagent": _succeeded(job)}, slots=b, metrics=Metrics(), tick_seconds=1.0,
            clock=lambda: NOW)
        await delivery.tick()
        assert spoken == [] and (await jobs.get(job.id)).state.value == "pending"

        # Lost-job notice: not told, counted busy.
        told = Metrics()
        access = IdentityAccess.for_files(persons=Persons({}, {}), policy=permissive_policy())
        await _tell_about_lost_jobs([job], speak, b, told, permissive_policy(), access)
        assert spoken == [] and told.get("nora_compute_lost_told_total", outcome="busy") == 1
    finally:
        await jobs.aclose()

    # Relay: it says it did not go.
    relay, fire, _ = _relay(_policy(), slots=b)
    assert (await _send(relay))["status"] == "unavailable" and fire.spoken == []

    # Words their asker approved, and a link notice: both wait for a later look.
    assert await relay.say_approved(
        room="signal", text="generated words", requester=MILES, from_platform="discord",
        from_conversation_id=DISCORD_ROOM, sources=Lineage(), say=speak) == "busy"
    account = ManagedAccount("account-1", "person-1", "signal", frozenset(
        {Identifier("signal", "uuid", DIRECT[1])}), AccountState.BOUND)
    assert not await DirectNotices(
        adapters={"signal": SinkSender()}, records=None, doctrine_store=None, canary="",
        metrics=Metrics(), slots=b).deliver(account, "generated notice")
    assert spoken == []

    # Positive control: once A lets go, B takes every one of them.
    for key in rooms:
        await a.release_and_dispatch(key)
        assert await b.try_acquire(key) is not None


async def test_an_unreadable_slot_is_busy_never_free_and_never_confirms_a_send(
    processes, store, doctrine,
):
    a = processes(kind=_Breaks)
    a._holds.broken = True
    assert await a.try_acquire(ROOM) is None
    assert not a.held(ROOM)  # nothing stranded here: it can try again
    with pytest.raises(sa.exc.OperationalError):
        await a.taken(ROOM)

    a._holds.broken = False
    hold = await a.try_acquire(ROOM)
    sink = SinkSender()
    outcomes: list = []

    async def speak():
        deliverer = _deliverer(store, doctrine, sink)
        a._holds.broken = True  # the store goes away under the holder
        outcomes.append((await deliverer.deliver("never sent"), deliverer.last_outcome))

    with pytest.raises(HoldLost):
        await hold.run(speak())
    assert sink.texts == [] and outcomes == [(False, "hold_unconfirmed")]
    assert await store.recent(conversation_id="g1", limit=1) == []  # no audit row, no act
    await a.release_and_dispatch(ROOM)


_HOLDER_PROCESS = """
import asyncio, sys
from nora.engagement.slots import ConversationSlots
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.room_holds import SqlRoomHolds

async def main(url):
    slots = ConversationSlots(
        maxlen=1, spawn=asyncio.ensure_future, holds=SqlRoomHolds(create_sql_engine(url)))
    hold = await slots.try_acquire(("signal", "g1"))
    print(hold.holder, flush=True)
    await asyncio.get_running_loop().run_in_executor(None, sys.stdin.read)

asyncio.run(main(sys.argv[1]))
"""


async def test_a_killed_holder_frees_the_room_when_its_hold_expires(clean_pg_url, processes):
    holder = await asyncio.create_subprocess_exec(
        sys.executable, "-c", _HOLDER_PROCESS, clean_pg_url, cwd=ROOT,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
    )
    b = processes()
    try:
        assert holder.stdout is not None
        killed = (await holder.stdout.readline()).decode().strip()
        assert (await _row(clean_pg_url))[0] == killed
        assert await b.try_acquire(ROOM) is None

        os.kill(holder.pid, signal.SIGKILL)  # no clean shutdown
        await holder.wait()
        assert await b.try_acquire(ROOM) is None  # its hold still runs

        await _age(clean_pg_url)
        assert await b.try_acquire(ROOM) is not None
    finally:
        if holder.returncode is None:
            holder.kill()
            await holder.wait()


async def test_a_clean_stop_frees_the_room_at_once(clean_pg_url, processes):
    a, b = processes(), processes()

    async def turn():
        hold = await a.try_acquire(ROOM)
        try:
            await hold.run(asyncio.Event().wait())
        finally:
            await a.release_and_dispatch(ROOM)

    running = asyncio.create_task(turn())
    await _until(lambda: _sql(clean_pg_url, "SELECT 1 FROM room_hold"))
    assert await b.try_acquire(ROOM) is None
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert await _row(clean_pg_url) is None
    assert await b.try_acquire(ROOM) is not None


async def test_a_holder_that_loses_its_hold_stops_and_never_touches_the_new_holders_row(
    clean_pg_url, processes, often,
):
    a, b = processes(), processes()
    stopped = asyncio.Event()
    outcome: list = []

    async def work():
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    async def turn():
        hold = await a.try_acquire(ROOM)
        try:
            await hold.run(work())
        except HoldLost:
            outcome.append("lost")
        finally:
            await a.release_and_dispatch(ROOM)

    running = asyncio.create_task(turn())
    await _until(lambda: _row(clean_pg_url))
    first = (await _row(clean_pg_url))[1]
    # Positive control: while its hold lives the holder renews it.
    await _until(lambda: _changed(clean_pg_url, first))

    await _age(clean_pg_url)
    taken = await b.try_acquire(ROOM)
    assert taken is not None
    before = await _row(clean_pg_url)
    await asyncio.wait_for(running, timeout=5)
    assert stopped.is_set() and outcome == ["lost"]
    assert await _row(clean_pg_url) == before == (taken.holder, before[1])


async def _changed(url, held_until, room: str = NAME):
    row = await _row(url, room)
    return row is not None and row[1] != held_until


async def test_a_message_leaves_only_under_a_confirmed_hold(
    clean_pg_url, processes, store, doctrine,
):
    a, b = processes(), processes()
    hold = await a.try_acquire(ROOM)
    sink = SinkSender()
    outcomes: list = []

    async def speak():
        first = _deliverer(store, doctrine, sink)
        assert await first.deliver("under the hold")  # positive control
        await _age(clean_pg_url)
        assert await b.try_acquire(ROOM) is not None  # a peer holds the room now
        second = _deliverer(store, doctrine, sink)
        outcomes.append((await second.deliver("over the peer"), second.last_outcome))

    with pytest.raises(HoldLost) as lost:
        await hold.run(speak())
    assert not lost.value.args  # its text is logged, so it names no room
    assert sink.texts == ["under the hold"]
    assert outcomes == [(False, "hold_unconfirmed")]
    rows = await store.recent(conversation_id="g1", limit=5)
    assert [row.body for row in rows] == ["under the hold"]  # no row, no act for the other
    await a.release_and_dispatch(ROOM)


class _Polls(SinkSender):
    """The sink, on a platform with polls: it records each poll and vote that leaves."""

    def __init__(self) -> None:
        super().__init__()
        self.left: list[str] = []

    async def poll(self, *, question, **_kw):
        self.left.append(question)
        return SendResult(ok=True, timestamp=1, platform_message_id="1")

    async def vote(self, *, poll, **_kw):
        self.left.append(poll)
        return SendResult(ok=True)


async def _ask(deliverer, words: str) -> str:
    return await deliverer.poll(question=words, options=("yes", "no"), multiple=False)


async def _vote(deliverer, words: str) -> str:
    return await deliverer.vote(poll=words, options=("0",))


@pytest.mark.parametrize("act", [_ask, _vote])
async def test_a_poll_or_vote_leaves_only_under_a_confirmed_hold(
    clean_pg_url, processes, store, doctrine, act,
):
    a, b = processes(), processes()
    hold = await a.try_acquire(ROOM)
    sink = _Polls()
    outcomes: list = []

    async def speak():
        assert await act(_deliverer(store, doctrine, sink), "under the hold") == "sent"
        await _age(clean_pg_url)
        assert await b.try_acquire(ROOM) is not None  # a peer holds the room now
        outcomes.append(await act(_deliverer(store, doctrine, sink), "over the peer"))

    with pytest.raises(HoldLost):
        await hold.run(speak())
    assert sink.left == ["under the hold"] and outcomes == ["hold_unconfirmed"]
    await a.release_and_dispatch(ROOM)


async def test_a_poll_whose_hold_ran_out_while_it_was_recorded_does_not_leave(
    clean_pg_url, processes, store, doctrine, monkeypatch,
):
    a = processes()
    hold = await a.try_acquire(ROOM)
    sink = _Polls()

    async def speak():
        return await _ask(_deliverer(_Stalls(store, monkeypatch), doctrine, sink), "too late")

    assert await hold.run(speak()) == "hold_unconfirmed"
    assert hold.lost and not hold.spoke and sink.left == []
    await a.release_and_dispatch(ROOM)


class _Stalls:
    """The record store, on which the process freezes before writing: when it wakes, its clock
    is past its hold's lease and nothing was renewed."""

    def __init__(self, store, monkeypatch) -> None:
        self._store, self._monkeypatch = store, monkeypatch

    async def append(self, **kw):
        self._monkeypatch.setattr(slots, "monotonic", lambda: monotonic() + LEASE)
        return await self._store.append(**kw)

    def __getattr__(self, name):
        return getattr(self._store, name)


async def test_a_holder_that_stalls_after_confirming_past_its_hold_sends_nothing(
    clean_pg_url, processes, store, doctrine, monkeypatch,
):
    a = processes()
    hold = await a.try_acquire(ROOM)
    sink = SinkSender()
    outcomes: list = []

    async def speak():
        deliverer = _deliverer(_Stalls(store, monkeypatch), doctrine, sink)
        outcomes.append((await deliverer.deliver("too late"), deliverer.last_outcome))

    await hold.run(speak())  # the turn ends by itself: its own outcome says it was refused
    assert hold.lost and not hold.spoke
    assert sink.texts == []
    assert outcomes == [(False, "hold_unconfirmed")]
    [row] = await store.recent(conversation_id="g1", limit=5)
    assert row.delivery_status.value == "failed"  # recorded as not sent, never as sent
    await a.release_and_dispatch(ROOM)


async def test_a_queued_direct_turn_runs_next_with_no_slip_and_a_direct_turn_waits_for_a_peer(
    clean_pg_url, processes,
):
    spawned: list = []
    a = processes()
    a._spawn = spawned.append
    a.acquire(ROOM)
    first = await a.take(ROOM, within=0.2)
    assert first is not None
    ran: list = []

    async def queued():
        ran.append(await a.take(ROOM, within=0.2))

    a.enqueue(ROOM, queued)
    await a.release_and_dispatch(ROOM)
    assert a.held(ROOM) and a.depth(ROOM) == 0  # handed on at once: a new tag would queue
    assert (await _row(clean_pg_url))[0] == first.holder  # the row waits for the next turn
    await spawned[0]
    [second] = ran
    assert second is not None and (await _row(clean_pg_url))[0] == second.holder
    await a.release_and_dispatch(ROOM)
    assert await _row(clean_pg_url) is None

    b = processes()
    peer = await b.try_acquire(ROOM)
    a.acquire(ROOM)
    waiting = asyncio.create_task(a.take(ROOM, within=10))
    await asyncio.sleep(0.1)
    assert not waiting.done()
    await b.release_and_dispatch(ROOM)
    assert (await asyncio.wait_for(waiting, timeout=5)) is not None
    await a.release_and_dispatch(ROOM)

    peer = await b.try_acquire(ROOM)
    a.acquire(ROOM)
    assert await a.take(ROOM, within=0.2) is None  # its own bound: the room freed here
    assert not a.held(ROOM) and peer is not None


def _waiting(url: str):
    async def check() -> bool:
        return bool(await _sql(url, "SELECT 1 FROM pg_stat_activity WHERE"
                               " datname = current_database() AND wait_event_type = 'Lock'"
                               " AND query LIKE '%room_hold%'"))
    return check


async def test_a_take_cancelled_or_cut_leaves_no_room_held_past_its_expiry(
    clean_pg_url, processes,
):
    a, b = processes(), processes()
    await _sql(clean_pg_url, "INSERT INTO room_hold VALUES (:room, 'gone',"
                             " now() - interval '1 second')", room=NAME)
    locker = create_sql_engine(clean_pg_url)
    try:
        async with locker.connect() as held:
            await held.execute(sa.text("SELECT 1 FROM room_hold FOR UPDATE"))
            taking = asyncio.create_task(a.try_acquire(ROOM))
            await _until(_waiting(clean_pg_url))
            taking.cancel()
            with pytest.raises(asyncio.CancelledError):
                await taking
            await held.rollback()
    finally:
        await locker.dispose()
    assert not a.held(ROOM)  # free here at once
    hold = await a.try_acquire(ROOM)
    assert hold is not None  # and able to speak later

    await _sql(clean_pg_url, "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
                             " WHERE datname = current_database() AND pid <> pg_backend_pid()")
    assert await hold.confirm() is False  # a cut renewal is unknown: the hold ends
    await a.release_and_dispatch(ROOM)    # its release may be cut too; the row expires
    await _age(clean_pg_url)
    assert await b.try_acquire(ROOM) is not None
    await b.release_and_dispatch(ROOM)
    assert await a.try_acquire(ROOM) is not None


async def test_renewals_and_a_release_never_deadlock_and_add_no_history(clean_pg_url, processes):
    a = processes()
    hold = await a.try_acquire(ROOM)
    engine = create_sql_engine(clean_pg_url)
    other = SqlRoomHolds(engine)
    history = "SELECT count(*) FROM row_history"
    try:
        before = (await _sql(clean_pg_url, history))[0][0]
        renewals = [hold.confirm() for _ in range(10)]
        renewals += [other.renew(NAME, hold.holder) for _ in range(10)]
        assert all(await asyncio.wait_for(asyncio.gather(*renewals), timeout=10))
        assert (await _sql(clean_pg_url, history))[0][0] == before
        racing = [other.renew(NAME, hold.holder) for _ in range(10)]
        racing.append(other.release(NAME, hold.holder))
        await asyncio.wait_for(asyncio.gather(*racing), timeout=10)
        assert await _row(clean_pg_url) is None
    finally:
        await engine.dispose()


async def test_one_process_alone_speaks_as_before_and_waits_out_its_own_crash(
    clean_pg_url, processes,
):
    a = processes()
    hold = await a.try_acquire(ROOM)
    assert hold is not None and a.held(ROOM) and await a.taken(ROOM)
    assert await a.try_acquire(ROOM) is None
    assert await hold.run(asyncio.sleep(0, "said")) == "said"
    await a.release_and_dispatch(ROOM)
    assert not await a.taken(ROOM)

    crashed = await processes().try_acquire(ROOM)  # a process that never releases
    restarted = processes()
    assert crashed is not None and await restarted.try_acquire(ROOM) is None
    await _age(clean_pg_url)
    assert await restarted.try_acquire(ROOM) is not None


class _SlowClaims:
    """The job store, whose claim lasts until the room's hold was renewed: a slow preparation."""

    def __init__(self, store, url: str, room: str) -> None:
        self._store, self._url, self._room = store, url, room

    async def claim(self, job_id):
        hold, first = CURRENT_HOLD.get(), (await _row(self._url, self._room))[1]
        sure = hold._valid_until

        async def renewed():  # in the row and for the holder itself
            return hold._valid_until > sure and await _changed(self._url, first, self._room)

        await _until(renewed)
        return await self._store.claim(job_id)

    def __getattr__(self, name):
        return getattr(self._store, name)


def _delivery(store, slots, speak, job) -> ComputeJobPoller:
    return ComputeJobPoller(
        sending=ANYBODY, policy=permissive_policy(), store=store, speak=speak,
        backends={"subagent": _succeeded(job)}, slots=slots, metrics=Metrics(),
        tick_seconds=1.0, clock=lambda: NOW)


async def _confirmed_speech(spoken: list) -> str:
    """The fire path's send, reduced to its guard: confirm the room's hold, then speak."""
    if not await CURRENT_HOLD.get().confirm():
        return "failed_error"
    CURRENT_HOLD.get().spoke = True
    spoken.append("delivered")
    return "sent"


async def test_a_job_delivery_holds_its_room_through_a_slow_preparation(
    clean_pg_url, processes, often,
):
    a = processes()
    job, spoken = _job(), []
    jobs = _store(clean_pg_url, "a")
    try:
        await jobs.create(job)

        async def speak(occasion):
            return await _confirmed_speech(spoken)

        slow = _SlowClaims(jobs, clean_pg_url, f"{job.platform}:{job.conversation_id}")
        poller = _delivery(slow, a, speak, job)
        await poller.tick()
        assert spoken == ["delivered"]
        assert (await jobs.get(job.id)).state.value == "done"
    finally:
        await jobs.aclose()


async def test_a_job_whose_hold_is_lost_before_she_speaks_waits_for_the_next_tick(
    clean_pg_url, processes,
):
    a, b = processes(), processes()
    job, spoken = _job(), []
    jobs = _store(clean_pg_url, "a")
    try:
        await jobs.create(job)
        peers: list = []

        async def taken_then_speak(occasion):
            await _age(clean_pg_url, f"{job.platform}:{job.conversation_id}")
            peers.append(await b.try_acquire((job.platform, job.conversation_id)))
            return await _confirmed_speech(spoken)

        poller = _delivery(jobs, a, taken_then_speak, job)
        await poller.tick()
        assert spoken == [] and peers[0] is not None
        assert (await jobs.get(job.id)).state.value == "pending"  # never failed unsaid
        assert poller._metrics.get("nora_compute_jobs_delivered_total", outcome="deferred") == 1

        await b.release_and_dispatch((job.platform, job.conversation_id))
        poller._speak = lambda occasion: _confirmed_speech(spoken)
        await poller.tick()
        assert spoken == ["delivered"]  # delivered once, on the next tick
        assert (await jobs.get(job.id)).state.value == "done"
    finally:
        await jobs.aclose()


async def test_a_job_whose_hold_is_lost_while_it_is_prepared_waits_for_the_next_tick(
    clean_pg_url, processes,
):
    job, spoken = _job(), []
    jobs = _store(clean_pg_url, "a")
    try:
        await jobs.create(job)
        poller = _delivery(jobs, processes(), lambda occasion: _confirmed_speech(spoken), job)
        read_back = poller._read_back

        async def lost_after_the_claim(*args):
            CURRENT_HOLD.get().lose()
            await asyncio.sleep(0)

        poller._read_back = lost_after_the_claim
        await poller.tick()
        assert (await jobs.get(job.id)).state.value == "pending"  # not left in delivery

        poller._read_back = read_back
        await poller.tick()
        assert spoken == ["delivered"]
        assert (await jobs.get(job.id)).state.value == "done"
    finally:
        await jobs.aclose()


async def _sent_then_lost(occasion) -> str:
    """A turn that sent, then found its hold lapsed on a later message, and ended by itself."""
    CURRENT_HOLD.get().spoke = True
    CURRENT_HOLD.get().lost = True
    return "sent"


async def test_a_relay_that_sent_before_its_hold_was_lost_says_it_went(processes):
    fire = SimpleNamespace(speak=_sent_then_lost)
    relay, _, _ = _relay(_policy(), fire=fire, slots=processes())
    assert (await _send(relay))["status"] == "ok"


async def test_a_job_that_relayed_before_its_hold_was_lost_is_never_delivered_again(
    clean_pg_url, processes,
):
    a, job, heard = processes(), _job(), []
    jobs = _store(clean_pg_url, "a")

    async def relays_then_loses_its_room(occasion):
        other = await a.try_acquire(("signal", "another-room"))
        await other.run(_confirmed_speech(heard))
        await a.release_and_dispatch(("signal", "another-room"))
        CURRENT_HOLD.get().lose()
        await asyncio.sleep(0)

    try:
        await jobs.create(job)
        poller = _delivery(jobs, a, relays_then_loses_its_room, job)
        await poller.tick()
        await poller.tick()
        assert heard == ["delivered"]  # the other room hears it once
        assert (await jobs.get(job.id)).state.value == "failed"
    finally:
        await jobs.aclose()


async def test_a_job_delivered_before_its_hold_was_lost_is_done(clean_pg_url, processes):
    job = _job()
    jobs = _store(clean_pg_url, "a")
    try:
        await jobs.create(job)
        await _delivery(jobs, processes(), _sent_then_lost, job).tick()
        assert (await jobs.get(job.id)).state.value == "done"
    finally:
        await jobs.aclose()
