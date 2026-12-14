"""Share a turn deadline across tool calls because individual timeouts cannot bound cumulative
work across model rounds. Set around the turn's wait_for: its task copies the context it is
created in, so every tool Strands runs in the turn inherits the deadline.
"""

from __future__ import annotations

import time
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar

_DEADLINE: ContextVar[float | None] = ContextVar("nora_turn_deadline", default=None)


@contextmanager
def turn_deadline(seconds: float) -> Generator[None]:
    """Bind child work to the turn's actual timeout so tools cannot budget past cancellation."""
    token = _DEADLINE.set(time.monotonic() + seconds)
    try:
        yield
    finally:
        _DEADLINE.reset(token)


def seconds_left() -> float | None:
    """How long the enclosing turn has before its `wait_for` fires.

    `None` outside a turn — "no turn bounds this", which is not the same as
    "no time left" and must not be read as zero. Never negative.
    """
    deadline = _DEADLINE.get()
    if deadline is None:
        return None
    return max(0.0, deadline - time.monotonic())


_LOOK_DEADLINE: ContextVar[float | None] = ContextVar("nora_look_deadline", default=None)


@contextmanager
def look_deadline(seconds: float) -> Generator[None]:
    """Share the enclosing look's timeout with nested reads so their budget matches cancellation."""
    token = _LOOK_DEADLINE.set(time.monotonic() + seconds)
    try:
        yield
    finally:
        _LOOK_DEADLINE.reset(token)


def look_seconds_left() -> float | None:
    """How long the enclosing item look has before its `wait_for` fires.

    `None` outside a look's envelope — "no look bounds this", which is not
    the same as "no time left" and must not be read as zero. Never negative.
    """
    deadline = _LOOK_DEADLINE.get()
    if deadline is None:
        return None
    return max(0.0, deadline - time.monotonic())
