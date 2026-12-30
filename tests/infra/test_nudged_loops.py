"""Each loop that owns recorded work starts it when it is recorded, long before its own next look,
and still finds it at that look when nothing said so. The loops, their stores and Postgres are
real; the event loop's time stands still unless the test moves it."""



import asyncio
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from nora.app.bridge_queue import _LANES, WorkRunner
from nora.app.compute_poller import ComputeJobPoller
from nora.app.graph_observe import GraphObserve
from nora.app.loop_nudges import LoopNudges
from nora.app.proactive_poller import ProactivePoller
from nora.app.subagent_backend import SubagentBackend
from nora.app.subagent_runner import SubagentOutcome
from nora.app.wake_poller import WakePoller
from nora.config import CognitionConfig
from nora.domain.ports import LaunchRequest
from nora.domain.work_nudges import WorkKind
from nora.engagement.slots import ConversationSlots
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.compute_jobs import SqlComputeJobStore
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.work_nudges import send_after_commit
from nora.memory import WakeClosed
from nora.memory.adapters.proactive_claims import SqlProactiveClaims
from nora.memory.wire import graph_clock
from nora.obs.metrics import Metrics
from nora.policy import permissive_policy
from nora.testing.fakes import FakeAdapter
from tests.fakes import ANYBODY, HeldLoopTime
from tests.infra.test_cognitive_graph_admission import PASS
from tests.infra.test_cognitive_graph_admission import engine as engine
from tests.infra.test_compute_job_ownership import _job
from tests.infra.test_delivery_arbitration import _commit, _scheduled, _tool
from tests.infra.test_otp_sender import _record
from tests.infra.test_otp_sender import world as world
from tests.infra.test_proactive_claims import DUE, seed_due
from tests.infra.test_retrieval_scope import AT, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_wake_claims import claim_store, stimulus

NOON = datetime(2098, 1, 1, 12, 0, tzinfo=UTC)
#: Whether what records the work says so.
SAID = pytest.mark.parametrize("said", [True, False], ids=["nudged", "not nudged"])


@pytest.fixture
async def held():
    with HeldLoopTime() as time:
        yield time


class _Counted(LoopNudges):
    """Counts the loops now in their pause, so a test records work only once every loop waits."""

    waiting = 0

    def pause(self, kind):
        pause = super().pause(kind)
        sleep = pause.sleep

        async def counted(seconds):
            self.waiting += 1
            try:
                await sleep(seconds)
            finally:
                self.waiting -= 1

        pause.sleep = counted
        return pause


async def _looked(scenario, held: HeldLoopTime, nudges: _Counted) -> None:
    """The one loop has done what it was woken for: each read lets it start, however slow it is."""
    for _ in range(20):
        await SqlGraphStimuli(scenario.engine).read("any")

    async def waits():
        return nudges.waiting == 1

    await held.until(waits)
    await SqlGraphStimuli(scenario.engine).read("any")  # What that look started has run by now.


@asynccontextmanager
async def _running(held: HeldLoopTime, nudges: _Counted, loop: Awaitable[None], *, loops: int = 1):
    async def all_wait():
        return nudges.waiting == loops

    task = asyncio.ensure_future(loop)
    try:
        await held.until(all_wait)
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def _starts(
    held: HeldLoopTime, started: Callable[[], Awaitable[Any]], *, said: bool, interval: float,
) -> None:
    """Nudged, the work starts with no time passing; otherwise at the loop's own next look."""
    if not said:
        for _ in range(20):  # each check reads the database, so the loop had every chance
            assert not await started()
        held.advance(interval)
    await held.until(started)


class _Runner(WorkRunner):
    """The real claim loops over a dispatch that only ends the work."""

    async def _dispatch(self, work, key):
        await self._finish(work, "done")


@SAID
@pytest.mark.parametrize("kind", ["ingest", "turn"])
async def test_a_rooms_work_starts_when_it_is_recorded(engine, held, kind, said):
    nudges, store = _Counted(), SqlBridgeStore(engine)
    if said:
        send_after_commit(engine, nudges)
    runner = _Runner(store=store, redis=None, ingest=None, engagement=None, adapters={},
                     slots=ConversationSlots(maxlen=1, spawn=asyncio.ensure_future),
                     nudges=nudges)

    async def ended():
        return not await store.nonterminal_work()

    lanes = sum(workers for *_, workers in _LANES)
    async with _running(held, nudges, runner.run(), loops=lanes):
        async with engine.begin() as conn:
            await store.enqueue_work(
                conn, event_id=None, kind=kind, ordinal=1, platform="signal", account_key="a",
                conversation_id="room-1", payload={})
        await _starts(held, ended, said=said, interval=0.5)


class _Idle:
    async def run_once(self, *, unit=None): ...


@SAID
async def test_a_due_time_already_reached_is_published_when_it_is_recorded(engine, held, said):
    nudges = _Counted(lambda: NOON + timedelta(seconds=5))
    if said:
        send_after_commit(engine, nudges)
    observe = GraphObserve(
        clock=graph_clock(engine, lambda: NOON + timedelta(seconds=5)), matcher=_Idle(),
        verifier=_Idle(), watches=None, metrics=Metrics(), nudges=nudges)

    async def published():
        return await SqlGraphStimuli(engine).read(PASS.unit)

    async with _running(held, nudges, observe.run()):
        [entry] = await _commit(_tool(engine), _scheduled())
        assert entry["status"] == "admitted", entry
        await _starts(held, published, said=said, interval=60)


class _Seen(list):
    async def run(self, claim, target=None):
        self.append(claim)
        return WakeClosed()

    async def any(self):
        return bool(self)


class _Nowhere:
    async def resolve(self, due):
        return None


@SAID
async def test_a_reminder_fires_when_it_is_made_due(scenario, held, said):
    nudges, fired = _Counted(lambda: DUE), _Seen()
    if said:
        send_after_commit(scenario.engine, nudges)
    poller = ProactivePoller(
        SqlProactiveClaims(scenario.engine),
        ConversationSlots(maxlen=1, spawn=asyncio.ensure_future), _Nowhere(), fired, lambda: DUE,
        tick_seconds=60, timeout_seconds=30, nudges=nudges)

    async def fires():
        await SqlGraphStimuli(scenario.engine).read("any")
        return await fired.any()

    async with _running(held, nudges, poller.run()):
        await seed_due(scenario)
        await _starts(held, fires, said=said, interval=60)


class _Failing:
    """A turn that fails at once; `began` says when, on the loop's own time."""

    def __init__(self, store, clock) -> None:
        self._store, self._clock, self.began = store, clock, []

    async def run(self, claim, target):
        self.began.append(self._clock())
        await self._store.settle(claim, self._clock())
        raise RuntimeError("generated model failure")


async def test_a_failing_reminder_is_tried_when_its_rest_ends_and_no_nudge_makes_it_sooner(
    scenario, held,
):
    def clock():
        return DUE + timedelta(seconds=held() - held.start)

    nudges, store = _Counted(clock), SqlProactiveClaims(scenario.engine)
    turn = _Failing(store, clock)
    poller = ProactivePoller(
        store, ConversationSlots(maxlen=1, spawn=asyncio.ensure_future), _Nowhere(), turn, clock,
        tick_seconds=36000, timeout_seconds=30, nudges=nudges)

    await seed_due(scenario)
    async with _running(held, nudges, poller.run()):
        for _ in range(8):
            await _looked(scenario, held, nudges)
            nudges.send(WorkKind.REMINDER, UNIT)
            await _looked(scenario, held, nudges)
            held.advance(60)
    assert turn.began == [DUE + timedelta(minutes=minute) for minute in (0, 1, 3, 7)]


def _reflecting(scenario, held, nudges, passes) -> WakePoller:
    return WakePoller(
        claim_store(scenario), passes, Metrics(), nudges=nudges,
        clock=lambda: AT + timedelta(seconds=held() - held.start),
        config=CognitionConfig(tick_seconds=3600, quiet_seconds=100, cue_quiet_seconds=100,
                               batch_min=1, cooldown_seconds=0))


@SAID
async def test_a_reflection_starts_when_a_clock_change_is_recorded(scenario, held, said):
    nudges, passes = _Counted(lambda: AT + timedelta(seconds=held() - held.start)), _Seen()
    if said:
        send_after_commit(scenario.engine, nudges)

    async def reflects():
        await SqlGraphStimuli(scenario.engine).read("any")
        return await passes.any()

    async with _running(held, nudges, _reflecting(scenario, held, nudges, passes).run()):
        await stimulus(scenario, "generated-deadline", kind="deadline")
        await _starts(held, reflects, said=said, interval=3600)


async def test_a_reflection_starts_when_its_unit_has_been_quiet_and_not_before(scenario, held):
    nudges, passes = _Counted(lambda: AT + timedelta(seconds=held() - held.start)), _Seen()
    send_after_commit(scenario.engine, nudges)

    async with _running(held, nudges, _reflecting(scenario, held, nudges, passes).run()):
        await stimulus(scenario, "generated-line", age=0)
        await _looked(scenario, held, nudges)  # not ready: it asks for the moment
        held.advance(99)
        await _looked(scenario, held, nudges)
        assert not passes
        held.advance(1.01)
        await held.until(passes.any)


class _Work:
    """A sub-agent whose run ends when the test says."""

    def __init__(self) -> None:
        self.done = asyncio.Event()

    async def run(self, **_kwargs):
        await self.done.wait()
        return SubagentOutcome(report="compared")


@SAID
async def test_a_finished_jobs_result_is_delivered_when_the_job_ends(engine, held, said):
    nudges, work, spoken = _Counted(), _Work(), []
    worker = SubagentBackend(runner=work, metrics=Metrics(), clock=lambda: AT,
                             requester_name=str, nudges=nudges if said else None)
    store = SqlComputeJobStore(engine)

    async def speak(event):
        spoken.append(event)
        return "sent"

    async def told():
        await store.pending(limit=1)
        return bool(spoken)

    poller = ComputeJobPoller(
        sending=ANYBODY,
        policy=permissive_policy(), store=store, backends={"subagent": worker}, speak=speak,
        slots=ConversationSlots(maxlen=1, spawn=asyncio.ensure_future), metrics=Metrics(),
        tick_seconds=10, clock=lambda: AT, nudges=nudges)
    job = await worker.launch(request=LaunchRequest(
        "compare two options", "signal", "conv-1", "group", "person-1"))
    await store.create(_job(backend_job_id=job))
    async with _running(held, nudges, poller.run()):
        work.done.set()
        await _starts(held, told, said=said, interval=10)
    assert "compared" in spoken[0].body


@SAID
async def test_a_sign_in_code_is_sent_when_it_is_asked_for(world, held, said):
    phone, nudges = FakeAdapter(), _Counted(world.clock)
    sender = world.process({"signal": phone}, nudges=nudges)
    if said:
        send_after_commit(world.engines[-1], nudges)

    async def sent():
        await sender._store.unclaimed(now=world.clock(), floor=timedelta(), platforms=["none"],
                                      limit=1)
        return bool(phone.sent)

    async with _running(held, nudges, sender.send_forever(interval_seconds=3600)):
        await _record(sender)
        await _starts(held, sent, said=said, interval=3600)


async def test_a_code_asked_for_in_another_process_waits_for_the_senders_own_look(world, held):
    phone, nudges = FakeAdapter(), _Counted(world.clock)
    sender, door = world.process({"signal": phone}, nudges=nudges), world.process()
    send_after_commit(world.engines[0], nudges)

    async def sent():
        await sender._store.unclaimed(now=world.clock(), floor=timedelta(), platforms=["none"],
                                      limit=1)
        return bool(phone.sent)

    async with _running(held, nudges, sender.send_forever(interval_seconds=1)):
        await _record(door)
        await _starts(held, sent, said=False, interval=1)
