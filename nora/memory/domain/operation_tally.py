"""Per-operation outcomes of the write verbs, collected per wake for its receipt.

A write tool call carries a list of operations, and the tool's own metric counts the call.
A run that needs each operation's outcome records them here; outside it, nothing is kept."""

from __future__ import annotations

from collections import Counter
from collections.abc import Generator, Iterable
from contextlib import contextmanager
from contextvars import ContextVar


class OperationTally:
    """Operations by outcome: admitted, refused or unavailable."""

    def __init__(self) -> None:
        self.counts: Counter[str] = Counter()

    def note(self, statuses: Iterable[str]) -> None:
        self.counts.update(statuses)

    def receipt(self) -> dict[str, int]:
        return {status: self.counts[status] for status in ("admitted", "refused", "unavailable")}


_RECORDING: ContextVar[OperationTally | None] = ContextVar("operation_tally", default=None)


@contextmanager
def recording_operations() -> Generator[OperationTally]:
    """Collect every write-verb operation's outcome inside the block."""
    tally = OperationTally()
    token = _RECORDING.set(tally)
    try:
        yield tally
    finally:
        _RECORDING.reset(token)


def operation_tally() -> OperationTally | None:
    """The tally being recorded, or None outside `recording_operations`."""
    return _RECORDING.get()
