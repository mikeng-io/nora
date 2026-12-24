"""Find the old situations that are over, for a person to look at before any is given its end."""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, tzinfo
from typing import Protocol, TypeVar

from nora.domain.blocks import ContextBlock, assemble, render_elements
from nora.domain.composed import compose_body
from nora.memory.app.reviser import FAILED_IN_A_ROW, NOTE_CHARS, Asked, answer_entries
from nora.memory.domain.situation_ends import (
    CLEARLY_PAST,
    OpenSituation,
    SituationEnd,
    end_of,
)

log = logging.getLogger("nora.memory.situation_ends")

BATCH = 10


class _Read(Protocol):
    @property
    def unit(self) -> str: ...
    @property
    def audience(self) -> tuple[object, ...]: ...


_Held = TypeVar("_Held", bound=_Read)

INSTRUCTION = """\
Each note is one situation an assistant recorded about people, a group, a project or a thing, with \
the day it was recorded. Say what kind of matter each note tells of:

- event: it takes place on a day or over some days and is over when they are over. Examples: a \
dinner, a trip, a client meeting, the day of a release.
- exchange: one moment or exchange that leaves nothing open. Examples: a joke, a picture somebody \
shared, a question that was answered, a report that was read.
- open: everything else, which is whatever is still to be done, decided, paid or answered, or may \
go on. Examples: a plan without a day, a move, an illness, a release that waits for approval.

When a note tells of several matters, or you are unsure, it is open.

For an event also give:
- last_day: its last day as YYYY-MM-DD.
- words: the words of the note that name that day, copied exactly. Leave both out when the note \
does not name the day.

Answer with JSON alone: \
{"notes": [{"n": 1, "kind": "event", "last_day": "2026-03-14", "words": "14 March"}]}
n is the note's number.
"""


class OpenSituations(Protocol):
    async def without_end(
        self, before: datetime, limit: int,
    ) -> tuple[Sequence[OpenSituation], int]:
        """Those told before `before` that no open intention hangs on, the oldest first, and how
        many were left out because one does."""
        ...


@dataclass
class EndsFound:
    """The counts may be printed; the situations are for the host's own files."""

    looked_at: int
    held_by_intention: int
    ends: list[SituationEnd] = field(default_factory=list)
    kept: Counter[str] = field(default_factory=Counter)
    calls: int = 0
    failed_calls: int = 0
    stopped: bool = False


def batches(held: Iterable[_Held]) -> list[tuple[_Held, ...]]:
    together: dict[tuple[object, ...], list[_Held]] = {}
    for one in held:
        together.setdefault((one.unit, *one.audience), []).append(one)
    return [tuple(group[i:i + BATCH]) for group in together.values()
            for i in range(0, len(group), BATCH)]


class Asking(Protocol):
    calls: int
    failed_calls: int
    stopped: bool


async def readings(
    held: Iterable[_Held], asked: Asked, instruction: str,
    render: Callable[[Sequence[_Held]], str], found: Asking, *, key: str, per_minute: float,
    sleep: Callable[[float], Awaitable[None]],
) -> AsyncIterator[tuple[_Held, Mapping[str, object] | None]]:
    """Each note with what the model says of it, None where it says nothing. Only notes with the
    same readers are asked about together, and too many failed calls in a row end the asking."""
    in_a_row = 0
    for batch in batches(held):
        entries: dict[int, dict] = {}
        if not found.stopped:
            if found.calls:
                await sleep(60.0 / per_minute)
            found.calls += 1
            try:
                answer = await asked.complete(system=instruction, prompt=render(batch))
                entries = answer_entries(answer, len(batch), key=key) or {}
                in_a_row = 0
            except Exception as exc:  # noqa: BLE001 — nothing was written, and a later call may go
                log.warning("situations: a call failed, error=%s", type(exc).__name__)
                found.failed_calls += 1
                in_a_row += 1
                found.stopped = in_a_row == FAILED_IN_A_ROW
        for n, one in enumerate(batch, 1):
            yield one, entries.get(n)


def render_situations_to_end(batch: Sequence[OpenSituation], zone: tzinfo) -> str:
    return assemble([ContextBlock(
        name="situations_to_end", order=10, key="turn", body=compose_body(render_elements(
            list(batch), tag="note",
            attrs=lambda s, i: (("n", str(i)),
                                ("recorded", s.told_at.astimezone(zone).strftime("%Y-%m-%d %a"))),
            body=lambda s: s.text[:NOTE_CHARS],
        )))], sep="\n\n")


async def find_ends(
    situations: OpenSituations, asked: Asked, now: datetime, zone: tzinfo, *,
    per_minute: float, limit: int,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> tuple[EndsFound, Sequence[OpenSituation]]:
    """Read each and say which are over. It writes nothing."""
    held, hung = await situations.without_end(now - CLEARLY_PAST, limit)
    found = EndsFound(len(held), hung)
    async for one, said in readings(
        held, asked, INSTRUCTION, lambda batch: render_situations_to_end(batch, zone), found,
        key="notes", per_minute=per_minute, sleep=sleep,
    ):
        end = end_of(one, said, now, zone)
        if isinstance(end, SituationEnd):
            found.ends.append(end)
        else:
            found.kept[end] += 1
    return found, held


def render_ends(found: EndsFound) -> list[str]:
    why = Counter(end.why for end in found.ends)
    lines = [
        "memory end-situations (dry run: nothing written to the memory)",
        f"  situations without an end: {found.looked_at + found.held_by_intention}, "
        f"{found.held_by_intention} left alone because an open intention hangs on them",
        f"  would end: {len(found.ends)}"
        + "".join(f"\n    {count} {reason}" for reason, count in sorted(why.items())),
        f"  would stay: {found.kept.total()}"
        + "".join(f"\n    {count} {reason}" for reason, count in sorted(found.kept.items())),
        f"  {found.calls} model call(s), {found.failed_calls} FAILED",
    ]
    if found.stopped:
        lines.append(f"  stopped after {FAILED_IN_A_ROW} failed calls in a row")
    return lines
