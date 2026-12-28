"""A bound that outlived the position kept per conversation."""

from __future__ import annotations

#: The bound on each store call around a turn, shared by `StandingConfig` and `FirePath`.
DEFAULT_STANDING_STORE_TIMEOUT_SECONDS = 5.0

