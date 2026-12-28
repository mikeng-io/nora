"""How a wake is produced, and the stops that are limits."""

from __future__ import annotations

from typing import Literal, get_args

#: How a wake is produced, as the metrics name it.
WakeMode = Literal["live"]
WAKE_MODES: tuple[str, ...] = get_args(WakeMode)


#: Check stop reasons because Strands can return normally after a bound interrupts the loop.
LIMIT_STOP_REASONS: tuple[str, ...] = (
    "limit_turns", "limit_total_tokens", "limit_output_tokens",
)
