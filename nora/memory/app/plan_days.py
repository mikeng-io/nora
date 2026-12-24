"""Find the day of the open plans that were stored without one, for a person to look at before any
is given it."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, tzinfo
from typing import Protocol

from nora.domain.blocks import ContextBlock, assemble, render_elements
from nora.domain.composed import compose_body
from nora.memory.app.reviser import FAILED_IN_A_ROW, NOTE_CHARS, Asked
from nora.memory.app.situation_ends import readings
from nora.memory.domain.plan_days import HeldPlan, PlanDay, day_of

INSTRUCTION = """\
Each note is one plan an assistant holds for a group of people, with the day it was recorded. Say \
on which day each takes place, only where the note itself names that day:

- first_day and last_day: the day as YYYY-MM-DD, the same one twice for something on one day. \
Count from the day the note was recorded.
- words: the words of the note that name the day or days, copied exactly, with the month where the \
note has it.
- part_of_day: morning, afternoon, evening or night, only when the note says so or what is planned \
says it by itself, such as evening for a dinner.

Leave a note out when it names no day, names several days to choose from, or says that the day is \
not settled. Never work out a day from anything but the note's own words, and never give a day \
other than the one the words mean because that one is past.

Answer with JSON alone: \
{"notes": [{"n": 1, "first_day": "2026-03-14", "last_day": "2026-03-14", "words": "14 March", \
"part_of_day": "evening"}]}
n is the note's number.
"""


class PlansWithoutDay(Protocol):
    async def plans_without_day(self, now: datetime, limit: int) -> Sequence[HeldPlan]:
        """The open plans that do not say when they begin, the oldest first."""
        ...


@dataclass
class DaysFound:
    """The counts may be printed; the plans are for the host's own files."""

    looked_at: int
    days: list[PlanDay] = field(default_factory=list)
    kept: Counter[str] = field(default_factory=Counter)
    calls: int = 0
    failed_calls: int = 0
    stopped: bool = False


def render_plans_to_date(batch: Sequence[HeldPlan], zone: tzinfo) -> str:
    return assemble([ContextBlock(
        name="plans_to_date", order=10, key="turn", body=compose_body(render_elements(
            list(batch), tag="note",
            attrs=lambda s, i: (("n", str(i)),
                                ("recorded", s.told_at.astimezone(zone).strftime("%Y-%m-%d %a"))),
            body=lambda s: s.text[:NOTE_CHARS],
        )))], sep="\n\n")


async def find_days(
    plans: PlansWithoutDay, asked: Asked, now: datetime, zone: tzinfo, *,
    per_minute: float, limit: int, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> tuple[DaysFound, Sequence[HeldPlan]]:
    """Read each and say which day it is on. It writes nothing."""
    held = await plans.plans_without_day(now, limit)
    found = DaysFound(len(held))
    async for one, said in readings(
        held, asked, INSTRUCTION, lambda batch: render_plans_to_date(batch, zone), found,
        key="notes", per_minute=per_minute, sleep=sleep,
    ):
        day = day_of(one, said, now, zone)
        if isinstance(day, PlanDay):
            found.days.append(day)
        else:
            found.kept[day] += 1
    return found, held


def render_days(found: DaysFound) -> list[str]:
    lines = [
        "memory date-plans (dry run: nothing written to the memory)",
        f"  open plans that do not say their day: {found.looked_at}",
        f"  would be given it: {len(found.days)}",
        f"  would stay: {found.kept.total()}"
        + "".join(f"\n    {count} {reason}" for reason, count in sorted(found.kept.items())),
        f"  {found.calls} model call(s), {found.failed_calls} FAILED",
    ]
    if found.stopped:
        lines.append(f"  stopped after {FAILED_IN_A_ROW} failed calls in a row")
    return lines
