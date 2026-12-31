"""A lesson or learned skill as the operator reads and retires it
(docs/design/cognition/learning.md)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol
from uuid import UUID

LessonState = Literal["live", "retired"]


@dataclass(frozen=True, slots=True)
class HeldLesson:
    """`kind` is its part of the graph. `support` and `contradiction` are None while nothing was
    counted, and those of a retired one, like what it cites, are of the one it ended."""

    id: str
    unit: str
    kind: Literal["lesson", "skill"]
    state: LessonState
    content: Any
    written_at: datetime
    support: int | None
    contradiction: int | None
    cites: tuple[str, ...]


def lesson_revision(one: HeldLesson) -> str:
    """Another one once anything the operator judges it by changed: what it says, what it cites
    or what came of it."""
    told = [one.id, one.state, one.content, one.support, one.contradiction, sorted(one.cites)]
    return hashlib.sha256(json.dumps(told, sort_keys=True).encode()).hexdigest()[:32]


class Lessons(Protocol):
    """It raises when the graph cannot be read."""

    async def lessons(
        self, units: Collection[str], *, state: LessonState | None = None, id_: str | None = None,
        before: tuple[datetime, str] | None = None, limit: int | None = None,
    ) -> tuple[HeldLesson, ...]:
        """The newest first; `before` is the place of the last one that was told. Without `state`
        both the live and the retired."""
        ...


def retirement_id(operation: UUID) -> str:
    """The id of the row by which the operator's `operation` retires a lesson."""
    return f"claim:{operation.hex}"
