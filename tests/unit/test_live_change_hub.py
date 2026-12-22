"""The change hub's bookkeeping on an injected clock: a refusal does the same work however many
streams are open, every way a stream ends frees its slot, nothing it started outlives it, and a
check that will not stop moves no deadline."""

from __future__ import annotations

import asyncio
import signal
import sys
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from nora.domain.api import Caller, CallerKind, ContractName
from nora.domain.documents import WRITTEN_COLLECTIONS, document_change
from nora.web.v1 import ChangeHub, ChangeTimings
from nora.web.v1.changes import ChangeStream
from tests.fakes import ManualClock, settle
from tests.unit.test_live_change_streams import ROOM_A, TIMINGS, World, _open, _world


def _person(n: int) -> Caller:
    return Caller(kind=CallerKind.PERSON, person_id=f"person-{n}", session_id=f"sess-{n}")


def _lines(call: Callable[[], Any]) -> int:
    """How many lines of Nora's code `call` runs: the work, not the time it takes."""
    count = 0

    def tracer(frame: Any, event: str, _arg: Any) -> Any:
        nonlocal count
        if "/nora/" in frame.f_code.co_filename:
            if event == "line":
                count += 1
            return tracer
        return None

    previous = sys.gettrace()  # a coverage tracer, when one runs, is put back
    sys.settrace(tracer)
    try:
        assert call() is None  # refused
    finally:
        sys.settrace(previous)
    return count


def _hub(others: int, *, total: int) -> ChangeHub:
    timings = ChangeTimings(**{**TIMINGS.__dict__, "per_person": 1, "total": total})
    hub = ChangeHub({}, timings, ManualClock())
    hub.listening(True)
    for n in range(others):
        stream = hub.open(_person(n), lambda: None)
        assert stream is not None
        stream.started = True  # running, as a served stream is, so a close keeps its slot a while
    return hub


@pytest.mark.parametrize("reason", ["per_person", "total", "not_listening"])
def test_a_refusal_does_the_same_work_with_two_or_255_other_streams(reason: str) -> None:
    work = []
    for others in (2, 255):
        hub = _hub(others, total=others + 2 if reason != "total" else others)
        asker = _person(999)
        if reason == "per_person":
            assert hub.open(asker, lambda: None) is not None
        if reason == "not_listening":
            hub.listening(False)
        work.append(_lines(lambda hub=hub, asker=asker: hub.open(asker, lambda: None)))
    assert work[0] == work[1] > 0


Ending = Callable[[World, ChangeStream, asyncio.Task[None]], Awaitable[None]]


async def _life(world: World, _s: ChangeStream, _t: asyncio.Task[None]) -> None:
    await world.clock.advance_to(TIMINGS.life + 1)


async def _lost(world: World, _s: ChangeStream, _t: asyncio.Task[None]) -> None:
    world.hub.listening(False)
    await settle()
    world.hub.listening(True)


async def _missed(world: World, _s: ChangeStream, _t: asyncio.Task[None]) -> None:
    world.hub.missed()
    await settle()


async def _session(world: World, _s: ChangeStream, _t: asyncio.Task[None]) -> None:
    world.sessions.end("sess-alice")
    await world.clock.advance_to(TIMINGS.check + TIMINGS.check_timeout)


async def _cancelled(_w: World, _s: ChangeStream, task: asyncio.Task[None]) -> None:
    task.cancel()  # the handler is cancelled when its client goes away
    await settle()


async def _released_twice(world: World, stream: ChangeStream, _t: asyncio.Task[None]) -> None:
    world.hub.release(stream)
    world.hub.release(stream)
    await settle()


async def _shutdown(world: World, _s: ChangeStream, _t: asyncio.Task[None]) -> None:
    await world.hub.shutdown()
    world.hub._closing = False  # so the test can open the door's full count again


@pytest.mark.parametrize("end", [_life, _lost, _missed, _session, _cancelled, _released_twice,
                                 _shutdown])
async def test_every_way_a_stream_ends_frees_its_slot(end: Ending) -> None:
    world = await _world()
    task = await _open(world)
    stream = next(iter(world.hub._streams))
    await end(world, stream, task)
    await settle()
    assert world.hub._total == 0 and world.hub._per_person == {}
    reopened = [await _open(world) for _ in range(TIMINGS.per_person)] if end is not _session \
        else []
    assert world.hub._total == len(reopened)
    await world.hub.shutdown()


async def test_a_stream_that_never_ran_frees_its_slot_and_holds_up_no_shutdown() -> None:
    world = await _world()
    caller = Caller(kind=CallerKind.PERSON, person_id="alice", session_id="sess-alice")
    stream = world.hub.open(caller, lambda: caller)
    assert stream is not None and world.hub._total == 1
    await asyncio.wait_for(world.hub.shutdown(), 1)  # its response never got as far as run()
    assert world.hub._total == 0 and world.hub._per_person == {}
    running = stream.run(lambda _frame: asyncio.sleep(0))
    with pytest.raises(StopIteration):  # a closed stream returns at once, starting nothing
        running.send(None)


def _ours() -> list[asyncio.Task[Any]]:
    return [t for t in asyncio.all_tasks() if any(
        name in repr(t.get_coro()) for name in ("ChangeStream", "reach", "named_viewable_rooms",
                                                 "check_many", "sleep_until"))]


class _Lingering:
    """An access rule that never answers and takes a few turns of the loop to stop."""

    async def reach(self, person_id: str) -> Any:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            for _ in range(5):
                await asyncio.sleep(0)
            raise


async def test_nothing_the_stream_started_is_alive_after_shutdown_with_a_check_in_flight() -> None:
    world = await _world()
    world.hub.audiences[ContractName.DOCUMENTS] = _Lingering()
    await _open(world)
    world.hub.received(document_change(ROOM_A, WRITTEN_COLLECTIONS))
    await world.clock.advance_to(1.5)  # a decision's question is now in flight
    assert _ours()
    await world.hub.shutdown()
    assert _ours() == []


class _Stubborn:
    """An access rule whose call ignores every cancellation until `let_go` is set."""

    def __init__(self) -> None:
        self.let_go = asyncio.Event()

    async def reach(self, person_id: str) -> Any:
        while not self.let_go.is_set():
            try:
                await self.let_go.wait()
            except asyncio.CancelledError:
                continue
        raise asyncio.CancelledError


async def test_a_check_that_resists_cancellation_moves_no_deadline() -> None:
    world = await _world()
    stubborn = _Stubborn()
    world.hub.audiences[ContractName.DOCUMENTS] = stubborn
    task = await _open(world)
    stream = next(iter(world.hub._streams))
    try:
        await world.clock.advance_to(TIMINGS.check + TIMINGS.check_timeout - 0.01)
        assert not stream._done.is_set()
        await world.clock.advance_to(TIMINGS.check + TIMINGS.check_timeout)
        assert stream._done.is_set() and not task.done()  # closed on time; the job holds on
        await world.clock.advance_to(TIMINGS.life)
        assert all(at <= TIMINGS.check for at, _ in world.frames)  # nothing sent after it
    finally:
        stubborn.let_go.set()
    await asyncio.wait_for(task, 1)
    assert _ours() == []


async def test_past_the_pending_bound_every_stream_closes_and_not_before() -> None:
    world = await _world()
    world.grants.down = True  # nothing is decided, so everything stays pending or held
    tasks = [await _open(world) for _ in range(2)]
    bound = TIMINGS.pending_bound
    for n in range(bound):
        world.hub.received(document_change(("signal", f"room-{n}"), ("documents",)))
    await settle()
    assert not any(task.done() for task in tasks)
    world.hub.received(document_change(("signal", "one-more"), ("documents",)))
    await settle()
    assert all(task.done() for task in tasks)


async def test_a_stream_ends_when_its_finished_work_is_not_yet_forgotten() -> None:
    world = await _world()
    caller = Caller(kind=CallerKind.PERSON, person_id="alice", session_id="sess-alice")
    stream = world.hub.open(caller, lambda: caller)
    assert stream is not None
    finished = stream._keep(asyncio.get_running_loop().create_future())
    finished.set_result(None)  # done, while the callback that forgets it is still queued
    stream.close()

    def stuck(_signum: int, _frame: Any) -> None:
        raise TimeoutError("ending the stream spun without yielding")

    previous = signal.signal(signal.SIGALRM, stuck)  # a spinning loop never yields to wait_for
    signal.setitimer(signal.ITIMER_REAL, 2.0)
    try:
        await stream.run(lambda _frame: asyncio.sleep(0))
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
    assert world.hub._total == 0
