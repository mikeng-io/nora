"""A person's `intake` dispute or forget: its record and the ports that decide and apply it."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

MemoryOperationKind = Literal["dispute", "forget"]
MemoryOperationOutcome = Literal["complete", "rejected"]
MemoryRejectionReason = Literal["no_such_claim", "operation_conflict"]


class MemoryCommitUncertainError(Exception):
    """An operation's commit answer was lost; whether it committed is unknown."""


@dataclass(frozen=True, slots=True)
class MemoryOperationIn:
    """One record to write with its effect, or alone for a rejection: ids only, never text."""

    actor: str
    id: UUID
    kind: MemoryOperationKind
    unit: str
    subject: str
    digest: str
    outcome: MemoryOperationOutcome
    reason: MemoryRejectionReason | None = None

    def __post_init__(self) -> None:
        if (self.outcome == "complete") != (self.reason is None):
            raise ValueError("a complete record has no reason; a rejected one has one")
        if self.reason == "operation_conflict":
            raise ValueError("a conflict is answered, never recorded")


@dataclass(frozen=True, slots=True)
class MemoryOperationRecord:
    """One stored dispute or forget record, read back only by its actor."""

    actor: str
    id: UUID
    kind: MemoryOperationKind
    unit: str
    subject: str
    digest: str
    outcome: MemoryOperationOutcome
    reason: MemoryRejectionReason | None
    recorded_at: datetime


@dataclass(frozen=True, slots=True)
class MemoryOperationWrite:
    """What a write did: `written` (this call's record), `repeat` (the same digest was there),
    `conflict` (the id holds another digest) or `gone` (the actor may not act on the claim)."""

    status: Literal["written", "repeat", "conflict", "gone"]
    record: MemoryOperationRecord | None = None


class ClaimActing(Protocol):
    """The one decision whether a person may dispute or forget a claim (`SqlSubjectClaims`)."""

    async def can_act(
        self, *, kind: MemoryOperationKind, actor: str, unit: str, claim_id: str,
        viewer_rooms: Collection[tuple[str, str]],
    ) -> bool:
        """Yes or no, never the claim's content."""
        ...


class MemoryOperations(Protocol):
    """Memory's operation records and the dispute and forget effects they are written with."""

    async def operation(
        self, *, actor: str, operation_id: UUID,
    ) -> MemoryOperationRecord | None:
        """One actor's record by id, or `None`."""
        ...

    async def record_rejection(self, record: MemoryOperationIn) -> MemoryOperationWrite:
        """Write a record that applied nothing, unless the id already holds one."""
        ...

    async def apply(self, record: MemoryOperationIn, *, at: datetime) -> MemoryOperationWrite:
        """Under the unit's claim lock: answer a recorded id, else decide the claim's state part
        of `ClaimActing.can_act` again on the locked row and, when it holds, apply the effect
        and record it in one transaction. Raises `MemoryCommitUncertainError` when the commit
        answer is lost."""
        ...
