"""The step that names things after a wake: when it runs, on what, and that it costs the wake
nothing."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from nora.app.thing_naming import WakeThings
from nora.app.wake_poller import WakePoller
from nora.config import CognitionConfig
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.provenance import instruction_sha256
from nora.domain.usage import usage_unit
from nora.instructions.dreamer import DreamerInstructions
from nora.memory import (
    PassContext,
    ReadingRoom,
    WakeClaim,
    WakeClosed,
    WakeFailed,
    WakeGroup,
)
from nora.obs.metrics import Metrics

NOW = datetime(2026, 12, 24, 9, tzinfo=UTC)


def stimulus(graph_id: str) -> GraphStimulus:
    return GraphStimulus("u", "new_item", graph_id, NOW, "messages")


SEEN, LEFT, CLOSED_OFF = map(stimulus, ("seen", "left", "closed-off"))


def ended(*, room: str | None = None, **closed: Any) -> WakeClosed:
    context = PassContext("u", room, room is not None, "wake", "reflection", "pass", "trace", "m",
                          "code", "of the wake", "skill", "config", "identity", "policy")
    return WakeClosed(context=context, room=ReadingRoom("", ""), **closed)


class World:
    """One due wake that ends as told, with its store, its rooms and what names things."""

    def __init__(self, outcome: Any, *, naming: Any = None) -> None:
        self.outcome, self.naming = outcome, naming
        self.done: list[Any] = []
        self.metrics = Metrics()

    async def recover(self, *_: Any) -> None: ...

    async def groups(self, *_: Any) -> Any:
        return (() if self.done else (WakeGroup("u", None),)), 0

    async def claim(self, group: WakeGroup, *_: Any) -> WakeClaim:
        return WakeClaim(group, (SEEN, LEFT, CLOSED_OFF), NOW, "quiet")

    async def run(self, _: WakeClaim) -> Any:
        return self.outcome

    async def settle(self, _: WakeClaim, outcome: Any, __: datetime) -> int:
        self.done.append(outcome)
        return 0

    async def name(self, context: Any, room: ReadingRoom, came_in: tuple[str, ...], *,
                   instruction: str, now: datetime) -> None:
        self.done.append((context, room, came_in, instruction, usage_unit()))
        if self.naming is not None:
            await self.naming()

    async def tick(self) -> None:
        things = WakeThings(
            self, DreamerInstructions(Path("nora/prompts/reflection"), metrics=self.metrics),
            self.metrics, seconds=0.05)
        poller = WakePoller(self, self, self.metrics, lambda: NOW, config=CognitionConfig(),
                            after=things.name)
        await poller.poll()
        await poller.drain()
        assert not poller._running

    def counted(self, outcome: str) -> float:
        return self.metrics.get("nora_thing_naming_total", outcome=outcome)


@pytest.mark.parametrize("direct", [False, True])
async def test_after_a_wake_what_it_was_shown_is_named_with_its_authority(direct) -> None:
    closed = ended(room="portal:p1" if direct else None, left_out=(LEFT,), unreadable=(CLOSED_OFF,))
    world = World(closed)
    await world.tick()
    settled, (context, room, came_in, instruction, unit) = world.done
    assert settled is closed and came_in == ("seen",) and room is closed.room
    assert "Name at most four" in instruction
    assert context == replace(closed.context, rev_instruction=instruction_sha256(instruction))
    # What a private chat costs is filed under no unit.
    assert unit == (None if direct else "u")


async def test_nothing_is_named_after_a_wake_that_failed() -> None:
    world = World(WakeFailed("error"))
    await world.tick()
    assert world.done == [world.outcome]


async def _fails() -> None:
    raise ConnectionError("generated")


@pytest.mark.parametrize(("naming", "counted"), [
    (lambda: asyncio.sleep(5), "timeout"), (_fails, "failed"),
], ids=["slow", "broken"])
async def test_naming_that_is_slow_or_breaks_leaves_the_wake_as_it_ended(naming, counted) -> None:
    world = World(ended(), naming=naming)
    await world.tick()
    assert world.done[0] is world.outcome and len(world.done) == 2
    assert world.counted(counted) == 1
