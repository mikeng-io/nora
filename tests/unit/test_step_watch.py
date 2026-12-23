"""How a turn's steps are named and written beside it (docs/design/web/chat.md)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from nora.agent import step_watch
from nora.agent.step_watch import StepWatch


class _Surface:
    """Records each step it is told, once `free` lets it."""

    def __init__(self, *, free: bool = True) -> None:
        self.told: list[str | None] = []
        self.free = asyncio.Event()
        if free:
            self.free.set()

    async def at_step(self, step: str | None) -> None:
        self.told.append(step)
        await self.free.wait()


async def _settle(tasks: list[asyncio.Task[None]]) -> None:
    await asyncio.gather(*tasks)


def _watch(surface: Any) -> tuple[StepWatch, list[asyncio.Task[None]]]:
    tasks: list[asyncio.Task[None]] = []
    (watch,) = step_watch.begin(surface, lambda coro: tasks.append(asyncio.create_task(coro)))
    return watch, tasks


@pytest.mark.parametrize(("tool", "arguments", "cancelled", "step"), [
    ("web_search", {"query": "x"}, False, "looking"),
    ("message_send", {"text": "x"}, False, "writing"),
    ("message_send", {"text": "x", "room": "r"}, False, "drafting"),
    ("document_revise", {}, False, None),
    ("web_browse", {}, False, "looking"),
    ("skills", {}, False, "reading"),
    ("tool_load", {}, False, "reading"),
    ("somebody_elses_tool", {}, False, None),
    ("web_search", {"query": "x"}, "vetoed", "reading"),
])
async def test_a_call_is_named_by_what_it_does_and_one_vetoed_or_her_own_leaves_the_step(
    tool, arguments, cancelled, step,
):
    surface = _Surface()
    watch, tasks = _watch(surface)
    await _settle(tasks)
    event: Any = SimpleNamespace(tool_use={"name": tool, "input": arguments},
                                 cancel_tool=cancelled)
    watch._before_tool(event)
    await _settle(tasks)

    assert surface.told == ["reading", *([] if step == "reading" else [step])]


async def test_a_slow_write_holds_up_nothing_and_only_the_newest_step_follows_it() -> None:
    surface = _Surface(free=False)
    watch, tasks = _watch(surface)
    await asyncio.sleep(0)
    watch.at("looking")
    watch.at("reading")
    watch.at("writing")
    assert surface.told == ["reading"] and len(tasks) == 1

    surface.free.set()
    await _settle(tasks)
    watch.at("writing")

    assert surface.told == ["reading", "writing"] and len(tasks) == 1


async def test_a_write_that_hangs_is_given_up_and_the_next_step_is_written(caplog) -> None:
    told: list[str | None] = []

    async def record(step: str | None) -> None:
        told.append(step)
        if step == "reading":
            await asyncio.Event().wait()

    tasks: list[asyncio.Task[None]] = []
    watch = StepWatch(record, lambda coro: tasks.append(asyncio.create_task(coro)), within=0.01)
    watch.at("reading")
    await asyncio.sleep(0)
    watch.at("writing")
    await asyncio.wait_for(_settle(tasks), 30)

    assert told == ["reading", "writing"]
    assert "a turn's step was not recorded: TimeoutError" in caplog.text


async def test_a_surface_that_says_no_steps_has_no_watch() -> None:
    assert step_watch.begin(object(), lambda coro: None) == ()
