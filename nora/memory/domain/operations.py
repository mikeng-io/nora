"""A person's `intake` dispute, forget or stop, and the operator's correction: its record and the
ports that decide and do it."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

ClaimOperationKind = Literal["dispute", "forget"]
PersonOperationKind = Literal["dispute", "forget", "stop"]
MemoryOperationKind = PersonOperationKind | Literal["correction"]
MemoryOperationOutcome = Literal["complete", "rejected"]
#: Why a stop applied nothing. `being_delivered`: Nora's message went out first.
StopRefusal = Literal[
    "no_such_thread", "already_ended", "owed_to_someone_else", "owed_to_no_one_person",
    "being_delivered",
]
PersonRejectionReason = Literal["no_such_claim", "operation_conflict"] | StopRefusal
#: Why a correction retired nothing. `stale_revision`: the lesson changed since it was read.
CorrectionRefusal = Literal["no_such_lesson", "stale_revision", "operation_conflict"]
MemoryRejectionReason = PersonRejectionReason | CorrectionRefusal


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
    #: With `stale_revision`, the one there was.
    revision: str | None = None

    def __post_init__(self) -> None:
        if (self.outcome == "complete") != (self.reason is None):
            raise ValueError("a complete record has no reason; a rejected one has one")
        if self.reason == "operation_conflict":
            raise ValueError("a conflict is answered, never recorded")


@dataclass(frozen=True, slots=True)
class MemoryOperationRecord:
    """One stored dispute, forget, stop or correction, read back only by its actor."""

    actor: str
    id: UUID
    kind: MemoryOperationKind
    unit: str
    subject: str
    digest: str
    outcome: MemoryOperationOutcome
    reason: MemoryRejectionReason | None
    recorded_at: datetime
    revision: str | None = None


@dataclass(frozen=True, slots=True)
class MemoryOperationWrite:
    """What a write did: `written` (this call's record), `repeat` (the same digest was there),
    `conflict` (the id holds another digest) or `gone` (the actor may not act on the claim)."""

    status: Literal["written", "repeat", "conflict", "gone"]
    record: MemoryOperationRecord | None = None


class ClaimActing(Protocol):
    """The one decision whether a person may dispute or forget a claim (`SqlSubjectClaims`)."""

    async def can_act(
        self, *, kind: ClaimOperationKind, actor: str, unit: str, claim_id: str,
        viewer_rooms: Collection[tuple[str, str]], outside: bool = False,
    ) -> bool:
        """Yes or no, never the claim's content; `outside`, of one an MCP client is told of."""
        ...


class ThreadStopping(Protocol):
    """The effect of a person's stop, written with its record."""

    async def stop(
        self, record: MemoryOperationIn, *, intention: str, owed_to: str, at: datetime,
    ) -> MemoryOperationWrite | StopRefusal:
        """End the open `intention` still owed to `owed_to`, its own act the witness, and commit
        both with the record, or raise `MemoryCommitUncertainError`. `gone` when it is no longer
        that open row; a refusal when it ended, or a delivery of it went out first."""
        ...


class LessonRetiring(Protocol):
    """The effect of the operator's correction, written with its record."""

    async def retire_lesson(self, record: MemoryOperationIn, *, seen: str) -> MemoryOperationWrite:
        """End the lesson `record` names if its revision is still `seen`, and commit that with the
        record, or commit the record of why not. Nothing can change the lesson between the check
        and the end. `MemoryCommitUncertainError` when the commit's answer was lost."""
        ...


class OperationRecords(Protocol):
    """Memory's operation records."""

    async def operation(
        self, *, actor: str, operation_id: UUID,
    ) -> MemoryOperationRecord | None:
        """One actor's record by id, or `None`."""
        ...

    async def record_rejection(self, record: MemoryOperationIn) -> MemoryOperationWrite:
        """Write a record that applied nothing, unless the id already holds one."""
        ...


class MemoryOperations(OperationRecords, Protocol):
    """Memory's operation records and the dispute and forget effects they are written with."""

    async def apply(self, record: MemoryOperationIn, *, at: datetime) -> MemoryOperationWrite:
        """Under the unit's claim lock, decide `can_act`'s state part again on the locked row,
        then commit effect and record together, or raise `MemoryCommitUncertainError`."""
        ...
