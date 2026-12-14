"""Use Unix minute ticks. Round deadlines up and the current clock down so work cannot become
eligible before its due instant.
"""

from __future__ import annotations

import math
import time
from datetime import UTC, datetime, timedelta

MILLISECONDS_PER_SECOND = 1000

#: Tick quantum: one minute, in milliseconds and as a `timedelta`.
TICK_SECONDS = 60
TICK_MS = TICK_SECONDS * MILLISECONDS_PER_SECOND
_TICK = timedelta(milliseconds=TICK_MS)
_EPOCH = datetime.fromtimestamp(0, tz=UTC)


def tick_of_ms(at_ms: int) -> int:
    """Floor to the containing minute because truncation toward zero merges distinct pre-epoch
    ticks.
    """
    return at_ms // TICK_MS


def due_tick_of_ms(target_ms: int) -> int:
    """The tick a deadline is DUE in: `ceil(target_ms / 60_000)` — the first
    tick boundary at or after the target, so an exact boundary is due in its
    own tick and nothing ever becomes eligible early."""
    return -((-target_ms) // TICK_MS)


def tick_of_at(at: datetime) -> int:
    """`tick_of_ms` on a `datetime`, computed on its microseconds — no float
    `timestamp()` rounding between a stored `timestamptz` and the tick the
    SQL generated column computed from it."""
    return (at - _EPOCH) // _TICK


def due_tick_of_at(at: datetime) -> int:
    """`due_tick_of_ms` on a `datetime`, microseconds-exact (see `tick_of_at`)."""
    return -((_EPOCH - at) // _TICK)


def tick_start_ms(tick: int) -> int:
    """The first millisecond of `tick` — the earliest instant at which a
    deadline with `due_tick == tick` is eligible."""
    return tick * TICK_MS


def seconds_to_boundary(interval_seconds: float, *, at: float | None = None) -> float:
    """Sleep to the next epoch-aligned boundary so processing time cannot accumulate as
    scheduling drift. An overrun lands on the next one: it may skip a pass, never lose due work.
    """
    now = time.time() if at is None else at
    delay = math.ceil(now / interval_seconds) * interval_seconds - now
    return delay if delay > 0 else interval_seconds
