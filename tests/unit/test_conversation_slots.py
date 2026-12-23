"""`ConversationSlots` with no shared store: one process's slot per room and its FIFO of direct
turns. Releasing and dispatching are ONE step, and a drained conversation retains nothing.
"""

from __future__ import annotations

import asyncio

from nora.domain.room_hold import CURRENT_HOLD
from nora.engagement.slots import ConversationSlots

KEY = ("signal", "conv-1")


def _slots(maxlen: int = 16) -> tuple[ConversationSlots, list]:
    spawned: list = []
    slots = ConversationSlots(maxlen=maxlen, spawn=lambda coro: spawned.append(coro))
    return slots, spawned


async def test_acquire_then_held_then_release():
    slots, _ = _slots()
    assert slots.held(KEY) is False
    slots.acquire(KEY)
    assert slots.held(KEY) is True
    await slots.release_and_dispatch(KEY)
    assert slots.held(KEY) is False


async def test_try_acquire_is_refused_while_held():
    slots, _ = _slots()
    assert await slots.try_acquire(KEY) is not None
    assert await slots.try_acquire(KEY) is None
    await slots.release_and_dispatch(KEY)
    assert await slots.try_acquire(KEY) is not None


async def test_release_dispatches_the_next_factory_and_reacquires():
    slots, spawned = _slots()
    slots.acquire(KEY)
    ran: list[str] = []

    async def _turn(name: str) -> None:
        ran.append(name)

    slots.enqueue(KEY, lambda: _turn("first"))
    slots.enqueue(KEY, lambda: _turn("second"))
    assert slots.depth(KEY) == 2

    await slots.release_and_dispatch(KEY)
    assert slots.held(KEY) is True          # re-acquired for the dequeued turn
    assert slots.depth(KEY) == 1
    assert len(spawned) == 1
    await spawned[0]
    assert ran == ["first"]


async def test_release_with_empty_queue_leaves_the_slot_free():
    slots, spawned = _slots()
    slots.acquire(KEY)
    await slots.release_and_dispatch(KEY)
    assert slots.held(KEY) is False
    assert spawned == []
    assert len(slots) == 0


async def test_nothing_is_retained_once_drained():
    slots, spawned = _slots()
    slots.acquire(KEY)

    async def _noop() -> None:
        return None

    slots.enqueue(KEY, _noop)
    await slots.release_and_dispatch(KEY)          # dequeues the only item
    await slots.release_and_dispatch(KEY)          # that turn finishes, nothing behind it
    assert len(slots) == 0
    assert slots.held(KEY) is False
    assert not slots._handoff
    for coro in spawned:
        coro.close()


async def test_a_hold_runs_its_work_in_its_own_task_and_names_itself_there():
    slots, _ = _slots()
    hold = await slots.try_acquire(KEY)
    assert hold is not None
    seen = []

    async def work() -> str:
        seen.append((CURRENT_HOLD.get(), asyncio.current_task()))
        return "done"

    assert await hold.run(work()) == "done"
    assert seen[0][0] is hold and seen[0][1] is not asyncio.current_task()
