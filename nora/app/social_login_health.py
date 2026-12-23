"""What the social poller records of its login. Its changes stay in the empty scope, which tells
memory what was watched; how it stands each tick has the status read's own scope, where silence
means that nothing was recorded (docs/design/web/status.md)."""

from __future__ import annotations

from collections.abc import Callable, Collection
from datetime import datetime, timedelta
from typing import Any

from nora.app.source_health import written_in_time
from nora.domain.ports import SocialSource, SourceHealthEvent, SourceHealthLog
from nora.domain.social_stream import Failed, FailureKind
from nora.domain.source_health import STATUS_SCOPE

#: The bridge's 400 for a request it will not send, so it answered. The adapter shape-checks the
#: igid and the username before they leave: on a back-fill page it is the cursor.
REFUSED_REQUEST = "invalid_id"
#: How long a query that was seen stale counts as stale. Nothing may read with it again for as
#: long as nobody posts, and a fault that nobody sees any more is not one.
STALE_COUNTS = timedelta(days=1)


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
        # Person -> whether anything asked about them was answered: this tick, and when last asked.
        self._asked: dict[str, bool] = {}
        self._last: dict[str, bool] = {}
        # Whether a read was due and nothing was asked yet.
        self._owed = False
        #: Kind of read -> when its query was last seen stale, by this process or one before it.
        self.stale: dict[str, datetime] = {}

    @property
    def answered(self) -> bool:
        """Whether any call this tick was answered: the bridge is up, so an unavailable page is
        the page's own."""
        return any(self._asked.values())

    def begin_tick(self) -> None:
        self._asked = {}
        self._owed = False

    def follows(self, persons: Collection[str], *, due: bool) -> None:
        """Take over who is followed now; what was found of anybody else counts no longer."""
        self._last = {person: found for person, found in self._last.items() if person in persons}
        self._owed = due

    def called(self, person: str, result: Any) -> None:
        """Note whether a call was answered. An id refused before it was sent asked nobody."""
        self._owed = False
        answered = not (isinstance(result, Failed) and result.kind is FailureKind.UNAVAILABLE
                        and result.detail != REFUSED_REQUEST)
        if answered or result.detail != "bad_target":
            self._asked[person] = self._asked.get(person, False) or answered
            self._last[person] = self._asked[person]

    def restore(self, kind: str, outcome: str, at: datetime) -> None:
        """Take over a recorded change of one kind of read."""
        if outcome == "stale_query":
            self.stale[kind] = at
        else:
            self.stale.pop(kind, None)

    async def end_tick(self, *, locked: bool, halted: bool, paused: bool) -> None:
        """Record how the login stands, the worst first, or nothing where that cannot be told."""
        if locked or halted:
            outcome = "locked" if locked else "halted"
        elif not self.answered and not await self._reads.connected():
            outcome = "unavailable"
        elif self._asked and not self.answered:
            # Connected, and no account was answered: the source's fault, or only theirs. Written
            # as `unknown` it would show everybody each try at one person's broken account.
            return
        else:
            stale = any(self._clock() - seen < STALE_COUNTS for seen in self.stale.values())
            outcome = "backed_off" if paused else "stale_query" if stale else "up"
            if outcome == "up" and not self._works():
                return
        await self._record(STATUS_SCOPE, outcome, "poll")

    def _works(self) -> bool:
        """Whether somebody was answered when last asked, or nobody had to be asked yet."""
        return any(self._last.values()) if self._last else not self._owed

    async def transition(self, scope: str, outcome: str, detail: str = "") -> None:
        await self._record(scope, outcome, "transition", detail)

    async def _record(
        self, scope: str, outcome: str, event: SourceHealthEvent, detail: str = "",
    ) -> None:
        if not await written_in_time(self._log.record(
            source=self.source, scope=scope, event=event, outcome=outcome,
            at_ms=int(self._clock().timestamp() * 1000), detail=detail,
        ), self.source):
            self._metrics.inc("nora_errors_total", stage="source_health")
