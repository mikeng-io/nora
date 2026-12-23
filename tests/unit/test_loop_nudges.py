"""The home version of the work nudge, on an event loop whose time only the test moves."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from nora.app.loop_nudges import LoopNudges
from nora.domain.work_nudges import WorkKind, send_nudge
from tests.fakes import HeldLoopTime, settle

T0 = datetime(2026, 12, 24, 9, 0, tzinfo=UTC)
ROOM = WorkKind.ROOM


class _Loop:
    """A loop that looks, then pauses for `interval`; it counts its looks."""

    def __init__(self, nudges: LoopNudges, kind: WorkKind, interval: float = 3600) -> None:
        self.looks = 0
        self.looking = asyncio.Event()
        self.looking.set()
        self._pause, self._interval = nudges.pause(kind), interval

    async def run(self) -> None:
        while True:
            self.looks += 1
            await self.looking.wait()
            await self._pause.sleep(self._interval)


@pytest.fixture
async def held():
    with HeldLoopTime() as time:
        yield time


@pytest.fixture
async def world(held):
    nudges = LoopNudges(lambda: T0 + timedelta(seconds=held() - held.start))
    loops = {kind: _Loop(nudges, kind) for kind in (ROOM, WorkKind.REMINDER)}
    tasks = [asyncio.create_task(loop.run()) for loop in loops.values()]
    await settle()
    yield nudges, loops
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def _at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


async def test_a_nudge_ends_the_wait_of_its_own_kinds_loop_only(world):
    nudges, loops = world
    nudges.send(ROOM, "a")
    await settle()
    assert (loops[ROOM].looks, loops[WorkKind.REMINDER].looks) == (2, 1)


async def test_a_loop_nobody_nudges_keeps_its_own_interval(world, held):
    _, loops = world
    held.advance(3599)
    await settle()
    assert loops[ROOM].looks == 1
    held.advance(2)
    await settle()
    assert loops[ROOM].looks == 2


async def test_a_nudge_during_a_look_ends_the_next_pause_and_only_that_one(world):
    nudges, loops = world
    loops[ROOM].looking.clear()
    nudges.send(ROOM, "a")
    await settle()
    nudges.send(ROOM, "b")  # it arrives while the second look is under way
    loops[ROOM].looking.set()
    await settle()
    assert loops[ROOM].looks == 3


async def test_a_nudge_for_later_starts_the_loop_then_and_not_before(world, held):
    nudges, loops = world
    nudges.send(ROOM, "a", _at(100))
    held.advance(99)
    await settle()
    assert loops[ROOM].looks == 1
    held.advance(1.1)
    await settle()
    assert loops[ROOM].looks == 2


@pytest.mark.parametrize("order", [(100, 40), (40, 100)])
async def test_the_earlier_of_two_times_for_one_key_stands_alone(world, held, order):
    nudges, loops = world
    for seconds in order:
        nudges.send(ROOM, "a", _at(seconds))
    held.advance(41)
    await settle()
    assert loops[ROOM].looks == 2
    held.advance(100)
    await settle()
    assert loops[ROOM].looks == 2


async def test_a_nudge_for_now_replaces_a_later_one_and_two_keys_keep_their_own_times(world, held):
    nudges, loops = world
    nudges.send(ROOM, "a", _at(40))
    nudges.send(ROOM, "b", _at(80))
    nudges.send(ROOM, "a")
    await settle()
    assert loops[ROOM].looks == 2
    held.advance(41)
    await settle()
    assert loops[ROOM].looks == 2
    held.advance(40)
    await settle()
    assert loops[ROOM].looks == 3


async def test_a_nudge_that_cannot_be_sent_is_dropped(caplog):
    class Broken(LoopNudges):
        def send(self, kind, key, at=None):
            raise ConnectionError("a private detail")

    send_nudge(Broken(), ROOM, "a")
    assert "nudge not sent (ConnectionError)" in caplog.text
    assert "private detail" not in caplog.text
