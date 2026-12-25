"""The record of one contract's operations, as a server's kinds are written against it, whatever
keeps it: Nora's database, or a file where a process has none (docs/design/api/conventions.md
«Operations»)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from nora.domain.api import (
    OperationAnswer,
    OperationOutcome,
    OperationRequest,
    Read,
    ReadRequest,
)


@dataclass(frozen=True)
class Ended:
    """How an effect ended, why when it was refused, and what else its kind's result says."""

    outcome: OperationOutcome
    reason: str | None = None
    said: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.outcome is OperationOutcome.PENDING:
            raise ValueError("a pending operation has not ended")


Effect = Callable[[OperationRequest], Awaitable[Ended]]


class OperationRecords(Protocol):
    """Holds an identity before its effect begins, so no repeat and no restart does it again."""

    async def submit(self, request: OperationRequest, *, effect: Effect) -> OperationAnswer[Any]:
        """Run `effect` once for this actor's identity, or answer as its record stands: another
        effect under it is `rejected`, and one begun without an end is `uncertain`."""
        ...

    async def get(self, request: ReadRequest) -> Read[Any]:
        """What became of an identity, for the actor it was recorded for alone."""
        ...
