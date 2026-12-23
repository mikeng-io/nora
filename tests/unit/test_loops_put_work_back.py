"""What each loop says about work it could not take, or that ended in its own memory."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from nora.app.compute_poller import ComputeJobPoller
from nora.app.loop_nudges import LoopNudges
from nora.app.proactive_poller import ProactivePoller
from nora.app.subagent_backend import SubagentBackend
from nora.app.subagent_runner import SubagentOutcome
from nora.app.wake_poller import WakePoller
from nora.config import CognitionConfig
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.models import ConversationTarget
from nora.domain.ports import JobResult, JobStatus, LaunchRequest
from nora.domain.room_hold import CURRENT_HOLD
from nora.domain.work_nudges import WorkKind
from nora.engagement.slots import ConversationSlots
from nora.memory import DueIntention, ProactiveClaim, WakeClaim, WakeClosed, WakeGroup
from nora.obs.metrics import Metrics
from nora.policy import permissive_policy
from nora.testing import FakeComputeBackend, FakeComputeJobStore
from tests.fakes import FakeClock, HeldLoopTime, settle
from tests.unit.test_compute_poller import _pending_job

NOW = datetime(2026, 12, 24, 9, 0, tzinfo=UTC)
ROOM = ("signal", "conv-1")
TICK = 60.0
NEXT_LOOK = NOW + timedelta(seconds=TICK)
NEXT_JOB_LOOK = NOW + timedelta(seconds=10)


class _Sent(LoopNudges):
    def __init__(self) -> None:
        super().__init__(lambda: NOW)
        self.sent: list[tuple[WorkKind, str, datetime | None]] = []

    def send(self, kind, key, at=None):
        self.sent.append((kind, key, at))


class _Silent(LoopNudges):
    """No nudge arrives, so the loop looks only by itself."""

    def send(self, kind, key, at=None): ...


class _Broken(LoopNudges):
    def send(self, kind, key, at=None):
        raise ConnectionError("no way out")


async def _runs(held, loop, seconds, *, each_second=lambda _second: None):
    """Run the loop for this much of the event loop's own time."""
    running = asyncio.create_task(loop)
    for second in range(seconds):
        await settle(20)
        each_second(second)
        held.advance(1)
    await settle(20)
    running.cancel()
    await asyncio.gather(running, return_exceptions=True)


def _slots() -> ConversationSlots:
    return ConversationSlots(maxlen=4, spawn=lambda _coro: None)


# --- reminders -------------------------------------------------------------------------------


class _Due:
    """A claim store with one due intention for each name, free again after every attempt."""

    def __init__(self, *names: str) -> None:
        self.due = tuple(DueIntention("home", name, "once", NOW, "signal:conv-1", None, "clock")
                         for name in names)
        self.looks = 0

    async def recover(self, now, bound): ...

    async def due_intentions(self, now):
        self.looks += 1
        return self.due

    async def claim(self, due, now):
        return ProactiveClaim(due, now)


class _Failing:
    def __init__(self) -> None:
        self.tried: list[str] = []

    async def run(self, claim, target):
        self.tried.append(claim.due.intention)
        raise RuntimeError("the pass failed")


class _Landing:
    async def resolve(self, due):
        return ConversationTarget(*ROOM, "group")


def _reminders(nudges, slots, *names, mono=None):
    turn = _Failing()
    return ProactivePoller(
        _Due(*names), slots, _Landing(), turn, lambda: NOW, tick_seconds=TICK,
        timeout_seconds=30, nudges=nudges, **({} if mono is None else {"mono": mono}),
    ), turn


async def test_a_reminder_whose_room_is_busy_is_looked_at_again_at_the_loops_own_pace():
    nudges, slots = _Sent(), _slots()
    await slots.try_acquire(ROOM)
    poller, turn = _reminders(nudges, slots, "one")
    await poller.poll()
    assert turn.tried == [] and nudges.sent == [(WorkKind.REMINDER, "home", NEXT_LOOK)]


async def test_a_reminder_that_was_tried_is_looked_at_again_at_the_loops_own_pace():
    nudges = _Sent()
    poller, turn = _reminders(nudges, _slots(), "one")
    await poller.poll()
    assert turn.tried == ["one"] and nudges.sent == [(WorkKind.REMINDER, "home", NEXT_LOOK)]


async def test_a_nudged_look_never_retries_a_failed_reminder_sooner_than_the_loop_would():
    mono = FakeClock()
    poller, turn = _reminders(_Sent(), _slots(), "one", mono=mono)
    for _ in range(3):
        await poller.poll(paced=True)
        mono.advance(TICK / 4)
    assert turn.tried == ["one"]
    mono.advance(TICK / 4)
    await poller.poll(paced=True)
    assert turn.tried == ["one", "one"]


class _TimesOut:
    """A pass that runs for a minute and fails; `began` says when, on the loop's own time."""

    def __init__(self, held) -> None:
        self._held, self.began = held, []

    async def run(self, claim, target):
        self.began.append((claim.due.intention, self._held() - self._held.start))
        await asyncio.sleep(60)
        raise TimeoutError


@pytest.mark.parametrize("others", [(), range(0, 1800, 7), (150,)],
                         ids=["alone", "among other nudges", "one nudge in the rest"])
async def test_reminders_that_keep_failing_are_retried_when_the_loop_would_by_itself(others):
    async def began(kind):
        with HeldLoopTime() as held:
            def clock():
                return NOW + timedelta(seconds=held() - held.start)

            def other(second):
                if second in others:
                    nudges.send(WorkKind.REMINDER, "home")

            nudges, turn, store = kind(clock), _TimesOut(held), _Due("one", "two")
            poller = ProactivePoller(
                store, _slots(), _Landing(), turn, clock, mono=held,
                tick_seconds=TICK, timeout_seconds=90, nudges=nudges)
            await _runs(held, poller.run(), 1800, each_second=other)
            return turn.began, store.looks

    by_itself, looks = await began(_Silent)
    assert by_itself[:4] == [("one", 0), ("two", 60), ("one", 180), ("two", 240)]
    nudged, nudged_looks = await began(LoopNudges)
    assert nudged == by_itself
    assert others or nudged_looks == looks


# --- reflection ------------------------------------------------------------------------------


class _Claims:
    """The claim store's answers: each unit has work, and gets a fresh claim when asked."""

    def __init__(self, *units: str) -> None:
        self.units = units

    async def groups(self, now, policy):
        return tuple(WakeGroup(unit, None) for unit in self.units), 0

    async def recover(self, now, bound, running=frozenset(), unit=None): ...

    async def claim(self, group, now, policy):
        stimulus = GraphStimulus(group.unit, "new_item", uuid4().hex, now, "messages")
        return WakeClaim(group, (stimulus,), now, "settled")

    async def settle(self, claim, outcome, now):
        return 0


class _Pass:
    def __init__(self) -> None:
        self.units: list[str] = []
        self.done = asyncio.Event()

    async def run(self, claim):
        self.units.append(claim.group.unit)
        await self.done.wait()
        return WakeClosed()


class _HeldByAPeer:
    seconds = 60.0

    async def take(self, room, holder, *, replaces=None):
        return False


def _reflections(nudges, *units, holds=None):
    runner = _Pass()
    return WakePoller(
        _Claims(*units), runner, Metrics(), lambda: NOW, holds=holds, nudges=nudges,
        config=CognitionConfig(tick_seconds=TICK, max_concurrent_sessions=1),
    ), runner


async def test_a_finished_reflection_calls_the_unit_that_waited_for_its_place():
    nudges = _Sent()
    poller, runner = _reflections(nudges, "home", "work")
    await poller.poll()
    await settle()
    assert runner.units == ["home"] and nudges.sent == []
    runner.done.set()
    await poller.drain()
    assert nudges.sent == [(WorkKind.REFLECTION, "work", None),
                           (WorkKind.REFLECTION, "home", NEXT_LOOK)]


async def test_the_freed_place_is_taken_without_waiting_for_the_next_look():
    poller, runner = _reflections(LoopNudges(lambda: NOW), "home", "work")
    running = asyncio.create_task(poller.run())
    await settle()
    assert runner.units == ["home"]
    poller._store.units = ("work",)
    runner.done.set()
    await settle()
    assert runner.units[:2] == ["home", "work"]
    running.cancel()
    await asyncio.gather(running, return_exceptions=True)


async def test_a_unit_a_peer_holds_is_looked_at_again_at_the_loops_own_pace():
    nudges = _Sent()
    poller, runner = _reflections(nudges, "home", holds=_HeldByAPeer())
    await poller.poll()
    assert runner.units == [] and nudges.sent == [(WorkKind.REFLECTION, "home", NEXT_LOOK)]


# --- jobs ------------------------------------------------------------------------------------


async def _jobs(nudges, slots, speak):
    store, backend = FakeComputeJobStore(), FakeComputeBackend()
    await store.create(_pending_job(backend_job_id="handle-1"))
    backend.set_result(job_id="handle-1", polls_before_done=0,
                       result=JobResult(status=JobStatus.SUCCEEDED, summary="done"))
    return ComputeJobPoller(
        policy=permissive_policy(), store=store, backends={"subagent": backend}, speak=speak,
        slots=slots, metrics=Metrics(), tick_seconds=10, clock=lambda: NOW, nudges=nudges)


async def test_a_job_result_whose_room_is_busy_is_looked_at_again_at_the_loops_own_pace():
    nudges, slots, spoken = _Sent(), _slots(), []
    await slots.try_acquire(ROOM)
    poller = await _jobs(nudges, slots, spoken.append)
    await poller.tick()
    assert spoken == [] and nudges.sent == [(WorkKind.JOB_RESULT, "handle-1", NEXT_JOB_LOOK)]


async def test_a_job_result_put_back_unsaid_is_looked_at_again_at_the_loops_own_pace():
    async def loses_the_room(_event):
        CURRENT_HOLD.get().lose()
        await asyncio.Event().wait()

    nudges = _Sent()
    poller = await _jobs(nudges, _slots(), loses_the_room)
    await poller.tick()
    assert nudges.sent == [(WorkKind.JOB_RESULT, "handle-1", NEXT_JOB_LOOK)]


class _Provider:
    """Each poll takes a second; `done` names the jobs that have finished."""

    def __init__(self, *done: str) -> None:
        self.done, self.polled = set(done), []

    async def poll(self, *, job_id):
        self.polled.append(job_id)
        await asyncio.sleep(1)
        return JobResult(JobStatus.SUCCEEDED if job_id in self.done else JobStatus.RUNNING)


async def test_busy_rooms_cause_no_more_provider_polls_than_the_loops_own_interval():
    async def polls(kind):
        with HeldLoopTime() as held:
            def clock():
                return NOW + timedelta(seconds=held() - held.start)

            def a_second_job_ends(second):
                if second == 20:  # between two looks, so it starts one of its own
                    provider.done.add("busy-2")
                    nudges.send(WorkKind.JOB_RESULT, "busy-2")

            nudges, slots, store = kind(clock), _slots(), FakeComputeJobStore()
            provider = _Provider("busy-1")
            for room in ("busy-1", "busy-2", "open-1", "open-2", "open-3"):
                await store.create(_pending_job(backend_job_id=room, conversation_id=room))
                if room.startswith("busy"):
                    await slots.try_acquire(("signal", room))
            poller = ComputeJobPoller(
                policy=permissive_policy(), store=store, backends={"subagent": provider},
                speak=None, slots=slots, metrics=Metrics(), tick_seconds=10, clock=clock,
                nudges=nudges)
            await _runs(held, poller.run(), 300, each_second=a_second_job_ends)
            return provider.polled.count("open-1")

    # The job that ended may bring one look forward; the rooms that stay busy bring none.
    assert await polls(LoopNudges) - await polls(_Silent) in (0, 1)


class _Runner:
    async def run(self, **_kwargs):
        return SubagentOutcome(report="compared")


def _worker(nudges) -> SubagentBackend:
    return SubagentBackend(runner=_Runner(), metrics=Metrics(), clock=lambda: NOW,
                           requester_name=str, nudges=nudges)


REQUEST = LaunchRequest("compare two options", *ROOM, "group", "person-1")


async def test_a_job_says_its_result_waits_only_once_it_can_be_read():
    seen = []

    class Reads(_Sent):
        def send(self, kind, key, at=None):
            super().send(kind, key, at)
            seen.append(worker.status(key).running)

    nudges = Reads()
    worker = _worker(nudges)
    job = await worker.launch(request=REQUEST)
    await settle()
    assert nudges.sent == [(WorkKind.JOB_RESULT, job, None)] and seen == [False]


async def test_a_job_cancelled_before_it_began_says_so_too():
    nudges = _Sent()
    worker = _worker(nudges)
    job = await worker.launch(request=REQUEST)
    await worker.cancel(job_id=job)
    assert (WorkKind.JOB_RESULT, job, None) in nudges.sent


# --- a nudge that fails ----------------------------------------------------------------------


async def test_a_nudge_that_fails_changes_nothing_a_loop_does():
    nudges = _Broken(lambda: NOW)
    poller, turn = _reminders(nudges, _slots(), "one", "two")
    await poller.poll()
    assert turn.tried == ["one", "two"]

    reflections, runner = _reflections(nudges, "home", "work")
    await reflections.poll()
    runner.done.set()
    await reflections.drain()
    await reflections.poll()
    await settle()
    assert runner.units == ["home", "home"]  # the lane and its place were freed
    await reflections.drain()

    slots = _slots()
    await slots.try_acquire(ROOM)
    await (await _jobs(nudges, slots, lambda _event: None)).tick()

    worker = _worker(nudges)
    job = await worker.launch(request=REQUEST)
    await settle()
    assert (await worker.poll(job_id=job)).status is JobStatus.SUCCEEDED
    assert worker._metrics.get("nora_subagent_jobs_total", outcome="done") == 1
