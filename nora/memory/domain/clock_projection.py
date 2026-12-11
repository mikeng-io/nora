"""What reads at a replay clock withheld, collected per wake for its receipt.

A read at a past clock τ shows each row as it stood at τ or not at all; what that costs
(exchanges spanning or changed since τ, spans still accruing, episodes shown open for want
of a held end, rows searched lexically only) is a loss the run states, never hides."""

from __future__ import annotations

from collections.abc import Generator, Iterable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Literal

Withheld = Literal[
    "spanning_exchanges", "changed_exchanges", "unavailable_spans",
    "lexical_only_open", "lexical_only_revised", "open_unproven",
]


@dataclass
class ClockProjection:
    """Graph ids each read at the wake's clock withheld, by reason."""

    withheld: dict[Withheld, set[str]] = field(default_factory=lambda: {
        "spanning_exchanges": set(), "changed_exchanges": set(), "unavailable_spans": set(),
        "lexical_only_open": set(), "lexical_only_revised": set(), "open_unproven": set(),
    })
    #: Vector searches whose scope was too large to count their lexical-only rows.
    uncounted_vector_scopes: int = 0

    def note(self, reason: Withheld, graph_ids: Iterable[str]) -> None:
        self.withheld[reason].update(graph_ids)

    def receipt(self) -> dict[str, int]:
        counts: dict[str, int] = {reason: len(ids) for reason, ids in self.withheld.items()}
        return {**counts, "uncounted_vector_scopes": self.uncounted_vector_scopes}


_RECORDING: ContextVar[ClockProjection | None] = ContextVar("clock_projection", default=None)


@contextmanager
def recording_clock_projection() -> Generator[ClockProjection]:
    """Collect what every read at a clock inside the block withheld."""
    projection = ClockProjection()
    token = _RECORDING.set(projection)
    try:
        yield projection
    finally:
        _RECORDING.reset(token)


def clock_projection() -> ClockProjection | None:
    """The projection being recorded, or None outside `recording_clock_projection`."""
    return _RECORDING.get()
