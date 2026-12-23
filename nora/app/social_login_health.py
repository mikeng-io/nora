"""What the social poller records of its login: every change, and once a tick how it stands, so
silence in the record means that nothing was recorded (docs/design/web/status.md)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from nora.app.source_health import written_in_time
from nora.domain.ports import SocialSource, SourceHealthEvent, SourceHealthLog
from nora.domain.social_stream import Failed, FailureKind

#: The bridge's 400 for a request it will not send, so it answered. The adapter shape-checks the
#: igid and the username before they leave: on a back-fill page it is the cursor.
REFUSED_REQUEST = "invalid_id"


class SocialLoginHealth:
    def __init__(
        self, *, reads: SocialSource, log: SourceHealthLog, metrics: Any,
        clock: Callable[[], datetime],
    ) -> None:
        self.source = f"social.{reads.network}"
        self._reads = reads
        self._log = log
        self._metrics = metrics
        self._clock = clock
        #: Whether any call this tick was answered: the bridge is up, so an unavailable page is
        #: the page's own.
        self.answered = False
        #: The kinds of read whose query went stale and that nothing has answered since. The
        #: record keeps them across a restart; when to try again is the poller's.
        self.stale: set[str] = set()

    def begin_tick(self) -> None:
        self.answered = False

    def called(self, result: Any) -> None:
        """Note whether a call was answered; one that was not may be the account's own fault."""
        if not (isinstance(result, Failed) and result.kind is FailureKind.UNAVAILABLE
                and result.detail != REFUSED_REQUEST):
            self.answered = True

    async def end_tick(self, *, locked: bool, halted: bool, paused: bool) -> None:
        """Record how the login stands, the worst first. Where no call was answered, the bridge
        is asked: neither an account nor the last tick can say whether it still works."""
        if locked or halted:
            outcome = "locked" if locked else "halted"
        elif not self.answered and not await self._reads.healthy():
            outcome = "unavailable"
        else:
            outcome = "backed_off" if paused else "stale_query" if self.stale else "up"
        await self._record("", outcome, "poll")

    async def transition(self, outcome: str, detail: str = "") -> None:
        await self._record("", outcome, "transition", detail)

    def restore(self, kind: str, outcome: str) -> None:
        """Take over one recorded change of a kind of read."""
        if outcome == "stale_query":
            self.stale.add(kind)
        else:
            self.stale.discard(kind)

    async def went_stale(self, kind: str, detail: str) -> None:
        if kind not in self.stale:
            self.stale.add(kind)
            await self._record(kind, "stale_query", "transition", detail)

    async def recovered(self, kind: str) -> None:
        if kind in self.stale:
            self.stale.remove(kind)
            await self._record(kind, "up", "transition")

    async def _record(
        self, scope: str, outcome: str, event: SourceHealthEvent, detail: str = "",
    ) -> None:
        if not await written_in_time(self._log.record(
            source=self.source, scope=scope, event=event, outcome=outcome,
            at_ms=int(self._clock().timestamp() * 1000), detail=detail,
        ), self.source):
            self._metrics.inc("nora_errors_total", stage="source_health")
