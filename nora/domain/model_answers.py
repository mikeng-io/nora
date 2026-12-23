"""Whether the model she answers people with does answer, as her own calls tell it
(docs/design/web/status.md#whether-her-model-answers)."""

from __future__ import annotations

import time
from collections.abc import Callable

#: How long an answer may be missing after a failure; she tries again meanwhile. Shorter than the
#: silence after which the last good reading lapses (`nora.app.status_api`).
PATIENCE_SECONDS = 180.0


class ModelAnswers:
    """What is known of the model in this process: nothing, that it answered, or since when not."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock
        self._answered_at: float | None = None
        self._failed_at: float | None = None

    def answered(self) -> None:
        self._answered_at, self._failed_at = self.clock(), None

    def failed(self, at: float) -> None:
        """A turn ended without an answer, its model failing first at `at`. Turns run side by side,
        so another may have been answered since."""
        if self._answered_at is not None and at < self._answered_at:
            return
        self._failed_at = at if self._failed_at is None else min(at, self._failed_at)

    def known(self) -> tuple[bool, float | None] | None:
        """Whether it answers, and if not since when. None while nobody can say: before the first
        call, and until a failure is `PATIENCE_SECONDS` old."""
        if self._failed_at is None:
            return None if self._answered_at is None else (True, None)
        if self.clock() - self._failed_at < PATIENCE_SECONDS:
            return None
        return False, self._failed_at
