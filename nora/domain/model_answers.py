"""Whether the model she answers people with does answer, as her own calls tell it
(docs/design/web/status.md#whether-her-model-answers)."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Literal

#: How long an answer may be missing after a failure; she tries again meanwhile. Shorter than the
#: silence after which the last good reading lapses (`nora.app.status_api`).
PATIENCE_SECONDS = 180.0


#: `not_asked`: no call has been answered or gone wrong yet. `unknown`: only the latter, and not for
#: `PATIENCE_SECONDS` yet or for what was in the request.
ModelState = Literal["up", "down", "no_model", "not_asked", "unknown"]


class ModelAnswers:
    """What is known of the model in this process. `has_model`: whether one is chosen."""

    def __init__(
        self, clock: Callable[[], float] = time.time, *, has_model: bool = True,
    ) -> None:
        self.clock, self._has_model = clock, has_model
        self._went_wrong = False
        self._answered_at: float | None = None
        self._failed_at: float | None = None

    def answered(self) -> None:
        self._answered_at, self._failed_at = self.clock(), None

    def went_wrong(self) -> None:
        """A call ended without an answer. Alone it is no outage, but something was asked."""
        self._went_wrong = True

    def failed(self, at: float) -> None:
        """A turn ended without an answer, its model failing first at `at`. Turns run side by side,
        so another may have been answered since."""
        if self._answered_at is not None and at < self._answered_at:
            return
        self._failed_at = at if self._failed_at is None else min(at, self._failed_at)

    def known(self) -> tuple[ModelState, float | None] | None:
        """How it is, and if it is down since when. None while what was last known still stands:
        after an answer, until a failure is `PATIENCE_SECONDS` old."""
        if not self._has_model:
            return "no_model", None
        if self._failed_at is not None:
            if self.clock() - self._failed_at >= PATIENCE_SECONDS:
                return "down", self._failed_at
            return ("unknown", None) if self._answered_at is None else None
        if self._answered_at is not None:
            return "up", None
        return ("unknown" if self._went_wrong else "not_asked"), None
