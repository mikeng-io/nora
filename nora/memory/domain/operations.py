"""A person's `intake` dispute or forget: its record and the port that applies it."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol, get_args
from uuid import UUID

MemoryOperationKind = Literal["dispute", "forget"]
MEMORY_OPERATION_KINDS: tuple[str, ...] = get_args(MemoryOperationKind)

MemoryOperationOutcome = Literal["complete", "rejected"]
MEMORY_OPERATION_OUTCOMES: tuple[str, ...] = get_args(MemoryOperationOutcome)

MemoryRejectionReason = Literal["no_such_claim", "stale_claim", "operation_conflict"]
#: Reasons a record holds; a conflict is answered, never written over the first record.
STORED_MEMORY_REJECTIONS: tuple[str, ...] = ("no_such_claim", "stale_claim")

#: Claim states a dispute or forget may still act on; any other applies nothing.
ACTIONABLE_CLAIM_STATES: frozenset[str] = frozenset({"live", "awaiting_weighing", "retired"})
#: A forget also takes a claim a dispute hid.
FORGETTABLE_CLAIM_STATES: frozenset[str] = ACTIONABLE_CLAIM_STATES | {"hidden"}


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
    current: str | None = None

    def __post_init__(self) -> None:
        if (self.outcome == "complete") != (self.reason is None):
            raise ValueError("a complete record has no reason; a rejected one has one")
        if self.reason == "operation_conflict":
            raise ValueError("a conflict is answered, never recorded")
        if (self.reason == "stale_claim") != (self.current is not None):
            raise ValueError("only a stale_claim rejection names the current claim")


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
    current: str | None
    recorded_at: datetime


@dataclass(frozen=True, slots=True)
class MemoryOperationWrite:
    """What a write did: `written` (this call's record), `repeat` (the same digest was there),
    `conflict` (the id holds another digest) or `gone` (the claim is past acting on)."""

    status: Literal["written", "repeat", "conflict", "gone"]
    record: MemoryOperationRecord | None = None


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

    async def current_claim(self, *, unit: str, claim_id: str) -> str | None:
        """The latest revision of a superseded claim, or `None` when it is not superseded."""
        ...

    async def apply(self, record: MemoryOperationIn, *, at: datetime) -> MemoryOperationWrite:
        """Under the unit's claim lock: answer a recorded id, else apply the effect and record it
        in one transaction. Raises `MemoryCommitUncertainError` when the commit answer is lost."""
        ...
