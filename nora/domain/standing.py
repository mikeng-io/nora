"""Two bounds that outlived the position kept per conversation."""

from __future__ import annotations

#: The bound on each store call around a turn, shared by `StandingConfig` and `FirePath`.
DEFAULT_STANDING_STORE_TIMEOUT_SECONDS = 5.0

#: A finding held for a room disappears from what is shown after this long.
WORKING_SET_TTL_HOURS = 48.0
