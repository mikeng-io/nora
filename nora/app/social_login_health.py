"""What the social poller records of its login: every change, and once a tick how it stands, so
silence in the record means that nothing was recorded (docs/design/web/status.md)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from nora.domain.ports import SourceHealthEvent, SourceHealthLog
from nora.domain.social_stream import Failed, FailureKind

#: The bridge's 400 for a request it will not send, so it answered. The adapter shape-checks the
#: igid and the username before they leave: on a back-fill page it is the cursor.
REFUSED_REQUEST = "invalid_id"


class SocialLoginHealth:
    def __init__(
        self, *, network: str, log: SourceHealthLog, metrics: Any, clock: Callable[[], datetime],
    ) -> None:
        self.source = f"social.{network}"
        self._log = log
        self._metrics = metrics
        self._clock = clock
        #: Whether any call this tick was answered: the bridge is up, so an unavailable page is
        #: the page's own.
        self.answered = False
        self._unanswered = False
        # What the last tick that called found; a tick with nothing due asked nobody.
        self._reached = True

    def begin_tick(self) -> None:
        self.answered = self._unanswered = False

    def called(self, result: Any) -> None:
        """Note whether a call was answered. An id refused before it was sent asked nobody."""
        if not (isinstance(result, Failed) and result.kind is FailureKind.UNAVAILABLE
                and result.detail != REFUSED_REQUEST):
            self.answered = True
        elif result.detail != "bad_target":
            self._unanswered = True

    async def end_tick(self, *, locked: bool, halted: bool, paused: bool, stale: bool) -> None:
        """Record how the login stands, the worst first."""
        if self.answered or self._unanswered:
            self._reached = self.answered
        outcome = (
            "locked" if locked else "halted" if halted else "backed_off" if paused
            else "unavailable" if not self._reached else "stale_query" if stale else "up")
        await self._record("", outcome, "poll")

    async def transition(self, scope: str, outcome: str, detail: str = "") -> None:
        await self._record(scope, outcome, "transition", detail)

    async def _record(
        self, scope: str, outcome: str, event: SourceHealthEvent, detail: str = "",
    ) -> None:
        written = await self._log.record(
            source=self.source, scope=scope, event=event, outcome=outcome,
            at_ms=int(self._clock().timestamp() * 1000), detail=detail,
        )
        if not written:
            self._metrics.inc("nora_errors_total", stage="source_health")
