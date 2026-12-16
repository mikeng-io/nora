"""Typed source-health state used to restart the collector."""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True, slots=True)
class HealthTransition:
    """The collector's persisted lifecycle state."""

    scope: str
    outcome: str
    at_ms: int
    marker: Literal["session", "clean_probe"] | None = None
    backoff_seconds: int | None = None
