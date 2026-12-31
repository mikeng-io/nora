"""A change of the memory in two steps: a plan somebody looks at, then its writes, each of which
is noted beside the plan so that a run cut short can go on and be taken back."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import TypeVar
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncEngine

import nora.memory as memory
from nora.agent.egress import LeakGuard
from nora.app.wake_rooms import WakeRoomSlots
from nora.doctrine.loader import Doctrine
from nora.engagement.slots import ConversationSlots
from nora.memory import Proposal, Refusal, Revise, Unavailable, operator_pass
from nora.persons import Persons
from nora.policy import Policy

T = TypeVar("T")


def beside(plan: Path, name: str) -> Path:
    return plan.with_name(f"{plan.stem}.{name}")


def write_private(path: Path, text: str) -> None:
    """A new file only its owner may read: it holds what the memory says."""
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
        out.write(text)


def spread(found: Sequence[T], most: int) -> list[T]:
    """Up to `most` of them from the whole length, not only the oldest."""
    step = max(1.0, len(found) / most)
    return [found[int(n * step)] for n in range(min(most, len(found)))]


def written_lines(path: Path) -> list[dict[str, str]]:
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def note_written(path: Path, row: dict[str, str]) -> None:
    """Each before it is written, so that a run cut short in between leaves nothing unknown."""
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a") as out:
        out.write(json.dumps(row) + "\n")


class Written:
    """What of a plan stands written now, by the id each situation had in it."""

    def __init__(self, path: Path, rows: Iterable[dict[str, str]]) -> None:
        self._path = path
        self._last = {row["was"]: row for row in rows}

    @classmethod
    async def read(cls, engine: AsyncEngine, path: Path) -> Written:
        rows = written_lines(path)
        # A change that was noted and then refused or cut short is in no table.
        stored = await memory.wire.SqlOpenSituations(engine).stored({row["id"] for row in rows})
        return cls(path, [row for row in rows if row["id"] in stored])

    def stands(self, was: str) -> bool:
        return was in self._last and "back" not in self._last[was]

    def current(self, was: str) -> str:
        """The id of the version that the plan's last change of it left."""
        return self._last[was]["id"] if was in self._last else was

    def note(self, unit: str, was: str, change: Revise, *, back: bool) -> None:
        id_ = change.replacement.id
        note_written(self._path, {"unit": unit, "id": id_, "was": was,
                                  **({"back": "yes"} if back else {})})


def operator_admission(engine: AsyncEngine, policy: Policy) -> memory.AdmissionService:
    """The admission of what the operator changes, who is held to no doctrine and speaks nowhere."""
    admission: memory.AdmissionService = memory.wire.admission(
        engine, Persons({}, {}), policy, LeakGuard(Doctrine((), "", "", "", "", 0), ""),
        content_checks=False,
        room_slots=WakeRoomSlots(policy, ConversationSlots(maxlen=1, spawn=asyncio.create_task)))
    return admission


async def write_change(
    engine: AsyncEngine, policy: Policy, unit: str, change: Proposal, shown: Iterable[str],
) -> tuple[str | None, str]:
    """Admit one change as the operator's: the id of the new row when it was, and what became of
    it."""
    [outcome] = (await operator_admission(engine, policy).admit(
        (change,), operator_pass(unit, uuid4()), shown)).outcomes
    if isinstance(outcome, Refusal):
        return None, f"refused: {outcome.reason}"
    if isinstance(outcome, Unavailable):
        return None, "unavailable"
    return outcome.id, "written"
