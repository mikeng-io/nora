"""Parts of an event's story left out one at a time, and what the reading of a prompt costs."""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from importlib import import_module
from typing import Any
from unittest.mock import patch

import sqlalchemy as sa
from sqlalchemy.engine import Engine

from nora.memory.adapters.pass_assembly import PassAssembler

PARTS = ("earlier", "whereabouts", "shared", "question")


def _none(*names: str) -> Any:
    """A read that finds nothing, in the shape of the one it stands for."""
    return lambda *_: sa.select(*(sa.null().label(name) for name in names)).where(sa.false())


@contextmanager
def without(parts: tuple[str, ...]) -> Iterator[None]:
    """Nora with these parts of an event's story left out; one without a story has none to lose."""
    if not parts:
        yield
        return
    events: Any = import_module("nora.memory.adapters.query_engine_events")
    questions: Any = import_module("nora.memory.adapters.wake_questions").SqlWakeQuestions

    async def asks_nothing(*_: Any) -> dict[str, list[float]]:
        return {}

    swaps = {
        "earlier": (events, "_earlier", _none("event", "row")),
        # Without it nobody is told of as elsewhere at all.
        "whereabouts": (events, "_company", lambda *_: []),
        "shared": (events, "_shared", _none("event", "row")),
        "question": (questions, "_asked_of_whereabouts", asks_nothing),
    }
    patches = [patch.object(*swaps[part]) for part in parts]
    for one in patches:
        one.start()
    try:
        yield
    finally:
        for one in patches:
            one.stop()


@contextmanager
def measured() -> Iterator[dict[str, float]]:
    """How long the reading for a pass takes, and how many statements it sends."""
    cost: dict[str, float] = {"read_seconds": 0.0, "read_statements": 0}
    inside = 0
    assemble = PassAssembler.assemble

    def counted(*_: Any) -> None:
        cost["read_statements"] += inside > 0

    async def timed(self: PassAssembler, *asked: Any, **how: Any) -> Any:
        nonlocal inside
        inside, started = inside + 1, time.monotonic()
        try:
            return await assemble(self, *asked, **how)
        finally:
            inside -= 1
            cost["read_seconds"] = round(
                cost["read_seconds"] + time.monotonic() - started, 3)

    sa.event.listen(Engine, "before_cursor_execute", counted)
    try:
        with patch.object(PassAssembler, "assemble", timed):
            yield cost
    finally:
        sa.event.remove(Engine, "before_cursor_execute", counted)
