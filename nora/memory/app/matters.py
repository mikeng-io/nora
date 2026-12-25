"""Find the open matters that are one and the same, for a person to look at before any is hung
under another."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, tzinfo
from typing import Protocol

from nora.domain.blocks import ContextBlock, assemble, render_elements
from nora.domain.composed import compose_body
from nora.memory.app.reviser import FAILED_IN_A_ROW, Asked, answer_groups

log = logging.getLogger("nora.memory.matters")

#: So many matters are asked about at once.
# ponytail: a unit with more open matters is asked about in pieces, in the order they end, so two
# that are one but far apart in that order are found only by a later run.
BATCH = 200
SAID_CHARS = 500

INSTRUCTION = """\
Each note is one open matter an assistant holds for the same people, with its day where it has \
one. The numbers in people stand for persons. Some notes are the same matter written down twice, \
or are only a part of another one: the list of who comes to a dinner, the question who pays for \
it, the draft of a release that is another note.

Name each group of notes that are one matter:
- main: the note that tells what the matter as a whole is. One that has parts already is always \
the main one.
- parts: the notes that are the same matter again, or that only make sense as a part of it.

A question about a matter is a part of it, however small: what to eat there, how to get there, who \
goes along, or whether something that was shared is meant for it. It need not call the matter by \
its name: the day of it, or the people who meet for it, is enough where only one matter fits.

Two events are two matters, even of the same people in the same week. Notes that only share a \
place, a subject or a person are not one matter. When you are unsure, leave them apart.

Answer with JSON alone: {"groups": [{"main": 3, "parts": [7, 9]}]}
The numbers are those of the notes. Give {"groups": []} when every note stands alone.
"""


@dataclass(frozen=True, slots=True)
class MatterToJoin:
    id: str
    sort: str | None
    title: str | None
    says: str
    valid_to: datetime | None
    people: frozenset[str]
    rooms: frozenset[str]
    #: Those of its rooms that are direct ones.
    direct: frozenset[str] = frozenset()
    #: How many hang under it already.
    parts: int = 0

    @property
    def name(self) -> str:
        return self.title or self.says[:80]


class MattersToJoin(Protocol):
    async def standing_alone(self, at: datetime) -> Mapping[str, Sequence[MatterToJoin]]: ...


@dataclass(frozen=True, slots=True)
class Joined:
    """The parts of one matter, by the matter they are parts of."""

    unit: str
    main: MatterToJoin
    parts: tuple[MatterToJoin, ...]


@dataclass
class JoinsFound:
    """The counts may be printed; the matters are for the host's own files."""

    looked_at: int = 0
    groups: list[Joined] = field(default_factory=list)
    calls: int = 0
    failed_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    stopped: bool = False


def render_matters_to_join(batch: Sequence[MatterToJoin], zone: tzinfo) -> str:
    numbers: dict[str, int] = {}
    for one in batch:
        for person in sorted(one.people):
            numbers.setdefault(person, len(numbers) + 1)

    def attrs(one: MatterToJoin, n: int) -> tuple[tuple[str, str], ...]:
        return (
            ("n", str(n)), ("sort", one.sort or ""), ("title", one.title or ""),
            ("until", f"{one.valid_to.astimezone(zone):%Y-%m-%d %a}" if one.valid_to else ""),
            ("people", " ".join(str(n) for n in sorted(numbers[p] for p in one.people))),
            ("parts", str(one.parts) if one.parts else ""),
        )

    return assemble([ContextBlock(
        name="matters_to_join", order=10, key="turn", body=compose_body(render_elements(
            list(batch), tag="note",
            attrs=lambda one, n: tuple(pair for pair in attrs(one, n) if pair[1]),
            body=lambda one: one.says[:SAID_CHARS],
        )))], sep="\n\n")


def groups_of(
    unit: str, batch: Sequence[MatterToJoin], said: Sequence[Mapping[str, object]],
) -> list[Joined]:
    """The groups an answer names, one step deep: a matter is a part once and never also a main,
    and one that has parts never becomes one."""
    taken: set[int] = set()
    found = []
    for group in said:
        main, parts = group.get("main"), group.get("parts")
        if not isinstance(parts, list):
            continue
        named = [n for n in dict.fromkeys((main, *parts))
                 if type(n) is int and 1 <= n <= len(batch) and n not in taken]
        if len(named) < 2 or named[0] != main:
            continue
        named.sort(key=lambda n: not batch[n - 1].parts)  # stable: else the main one stays first
        whole = batch[named[0] - 1]
        # What was said in a direct room never holds what others can see.
        under = [n for n in named[1:]
                 if whole.direct <= batch[n - 1].rooms and not batch[n - 1].parts]
        if under:
            taken.update((named[0], *under))
            found.append(Joined(unit, whole, tuple(batch[n - 1] for n in under)))
    return found


async def find_joins(
    matters: MattersToJoin, asked: Asked, now: datetime, zone: tzinfo, *, per_minute: float,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> JoinsFound:
    """Read the open matters of each unit and say which are one. It writes nothing."""
    found, in_a_row = JoinsFound(), 0
    for unit, held in (await matters.standing_alone(now)).items():
        found.looked_at += len(held)
        for at in range(0, len(held), BATCH):
            batch = held[at:at + BATCH]
            if found.stopped or len(batch) < 2:
                continue
            if found.calls:
                await sleep(60.0 / per_minute)
            found.calls += 1
            try:
                answer = await asked.complete(
                    system=INSTRUCTION, prompt=render_matters_to_join(batch, zone))
            except Exception as exc:  # noqa: BLE001 — nothing was written; a later call may go
                log.warning("matters: a call failed, error=%s", type(exc).__name__)
                said = None
            else:
                found.input_tokens += answer.input_tokens or 0
                found.output_tokens += answer.output_tokens or 0
                said = answer_groups(answer)
            if said is None:  # away, cut off or not to be read: none of this piece is joined
                found.failed_calls += 1
                in_a_row += 1
                found.stopped = in_a_row == FAILED_IN_A_ROW
                continue
            in_a_row = 0
            found.groups.extend(groups_of(unit, batch, said))
    return found


def render_joins(found: JoinsFound) -> list[str]:
    lines = [
        "memory join-matters (dry run: nothing written to the memory)",
        f"  open matters that stand alone: {found.looked_at}",
        f"  would hang {sum(len(g.parts) for g in found.groups)} under {len(found.groups)} others",
        f"  {found.calls} model call(s), {found.input_tokens} tokens in and "
        f"{found.output_tokens} out, {found.failed_calls} FAILED",
    ]
    if found.stopped:
        lines.append(f"  stopped after {FAILED_IN_A_ROW} failed calls in a row")
    return lines
