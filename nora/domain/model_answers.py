"""Whether the model she answers people with does answer, as her own calls tell it
(docs/design/web/status.md#whether-her-model-answers)."""

from __future__ import annotations

import math
import time
from collections.abc import Callable

#: How long a failure waits for another try. Shorter than the silence after which the last good
#: reading lapses (`nora.app.status_api`), so nothing is unknown in between.
PATIENCE_SECONDS = 180.0


class ModelAnswers:
    """What is known of the model in this process: nothing, that it answered, or since when not."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock
        self._answered = False
        self._failed_at: float | None = None
        self._failed_again = False

    def answered(self) -> None:
        self._answered, self._failed_at, self._failed_again = True, None, False

    def failed(self, *, asked_at: float, failed_at: float) -> None:
        """A turn that began at `asked_at` ended without an answer, its model failing first at
        `failed_at`."""
        if self._failed_at is None:
            self._failed_at = failed_at
        elif asked_at >= self._failed_at:
            self._failed_again = True

    def known(self) -> tuple[bool, float | None] | None:
        """Whether it answers, and if not since which full minute. None while nobody can say:
        before the first call, and while one failure stands alone."""
        if self._failed_at is None:
            return (True, None) if self._answered else None
        now, since = self.clock(), math.ceil(self._failed_at / 60) * 60.0
        if now < since or not (self._failed_again or now - self._failed_at >= PATIENCE_SECONDS):
            return None
        return False, since
