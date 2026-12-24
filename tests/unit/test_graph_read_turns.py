"""Unit tests: how many graph reads one person has under way at once."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from nora.memory.app.member_reads import read_twice
from nora.memory.app.read_turns import MOST_WAITING, ReadTurns
from nora.memory.domain.query_engine import GraphReadBudget
from nora.memory.domain.retrieval import RetrievalUnavailableError

#: Far less than a read waits for its turn below, far more than its own work takes.
SECONDS = 0.2
BUDGET = GraphReadBudget(1, 1, 1, 1, 1, SECONDS)


async def _settle() -> None:
    for _ in range(10):
        await asyncio.sleep(0)


async def test_a_persons_reads_take_turns_in_order_and_nobody_elses_wait() -> None:
    turns, under_way, ends = ReadTurns(2), [], [asyncio.Event() for _ in range(5)]

    async def _read(number: int, person: str) -> None:
        async with turns.of(person):
            under_way.append(number)
            await ends[number].wait()
            under_way.remove(number)

    async with asyncio.TaskGroup() as group:
        for number in range(4):
            group.create_task(_read(number, "a"))
        group.create_task(_read(4, "b"))
        await _settle()
        assert under_way == [0, 1, 4]
        ends[1].set()
        await _settle()
        assert under_way == [0, 4, 2]
        for end in ends:
            end.set()


async def test_a_read_given_up_while_it_waits_leaves_its_turn_to_the_next() -> None:
    turns, entered = ReadTurns(1), asyncio.Event()

    async def _read() -> None:
        async with turns.of("a"):
            entered.set()

    async with turns.of("a"):
        given_up = asyncio.create_task(_read())
        following = asyncio.create_task(_read())
        await _settle()
        given_up.cancel()
        await _settle()
        assert not entered.is_set()
    await asyncio.wait_for(following, 5)
    assert given_up.cancelled() and entered.is_set()


async def test_past_the_most_that_may_wait_a_read_is_refused_and_later_ones_are_not() -> None:
    turns, end = ReadTurns(1), asyncio.Event()

    async def _read() -> None:
        async with turns.of("a"):
            await end.wait()

    async with asyncio.TaskGroup() as group:
        for _ in range(MOST_WAITING):
            group.create_task(_read())
        await _settle()
        with pytest.raises(RetrievalUnavailableError):
            async with turns.of("a"):
                pass
        async with turns.of("b"):
            end.set()
    async with turns.of("a"):
        pass


async def _read_behind_another(work: Any) -> Any:
    """One graph read with `SECONDS` for itself, whose turn comes after twice as long."""
    turns, scope = ReadTurns(1), SimpleNamespace(
        units=frozenset({"u"}), rooms=frozenset(), direct_units=frozenset(), room_units={})

    class _Graph:
        @asynccontextmanager
        async def open_member(self, _unit: str, viewer: str, *_: Any) -> AsyncIterator[Any]:
            async with turns.of(viewer):
                yield SimpleNamespace(snapshot=scope)

    async def _people(_names: Any) -> dict[str, Any]:
        return {}

    async def _access(_viewer: str) -> Any:
        return scope

    async def _other() -> None:
        async with turns.of("a"):
            await asyncio.sleep(2 * SECONDS)

    other = asyncio.create_task(_other())
    await asyncio.sleep(0)
    guard: Any = SimpleNamespace(read_clock=lambda: datetime.now(UTC), active_people=_people)
    try:
        found, _ = await read_twice(_Graph(), guard, _access, SECONDS, BUDGET,
                                    "a", "u", work, lambda _: ())
        return found
    finally:
        await other


async def test_waiting_for_a_turn_costs_a_read_none_of_its_time() -> None:
    async def _work(_read: Any) -> str:
        return "read"

    assert await _read_behind_another(_work) == "read"


async def test_a_read_that_has_its_turn_still_ends_at_its_time_limit() -> None:
    async def _hangs(_read: Any) -> None:
        await asyncio.Event().wait()

    async with asyncio.timeout(10):  # a guard against a hang, not a bar
        with pytest.raises(TimeoutError):
            await _read_behind_another(_hangs)
