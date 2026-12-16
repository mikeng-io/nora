"""Serialize cards because Instagram also serves group chats. Back off up to 30 minutes on
challenges to avoid a ban. Leave young claims alone because another container may still own them.
Never retry abandoned posts with unknown outcomes because a duplicate public comment is worse than
silence."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta

from nora.app.summons import SummonsOccasion
from nora.app.summons_inbox import SummonsInbox
from nora.domain.summons import SummonsLedger, SummonsOutcome
from nora.obs.metrics import Metrics

log = logging.getLogger("nora.app.summons_consumer")

# Wait longer than the bridge's 30-second floor so a too_soon retry cannot fail for the same reason.
RETRY_SECONDS = 60.0

#: The longest the consumer pauses while backing off.
MAX_BACKOFF_SECONDS = 1800.0

#: How old a `claimed` or `flushing` row must be before the sweep closes it.
#: Far above one turn's timeout, so a row another process (an old container
#: overlapping a new one during a recreate) is still working is left alone.
CLAIM_TIMEOUT = timedelta(minutes=15)

#: Bridge codes that mean "the session needs a human" or "the bridge is
#: reconnecting". Every other failure is not a reason to wait longer.
_BACK_OFF = frozenset({"needs_human", "unavailable", "ledger_unavailable", "http_503"})


class SummonsConsumer:
    def __init__(
        self,
        *,
        inbox: SummonsInbox,
        occasion: SummonsOccasion,
        ledger: SummonsLedger,
        metrics: Metrics,
        clock: Callable[[], datetime],
    ) -> None:
        self._inbox = inbox
        self._occasion = occasion
        self._ledger = ledger
        self._metrics = metrics
        self._clock = clock
        self._backoff = 0.0
        self._pause = 0.0

    @property
    def pause_seconds(self) -> float:
        """Seconds the loop waits before its next step: 0, `RETRY_SECONDS`
        after a flush that stayed staged, or the backoff."""
        return self._pause

    def _note(self, outcome: SummonsOutcome) -> None:
        """Set the pause (and widen or clear the backoff) from one outcome."""
        if outcome.bridge_code in _BACK_OFF:
            self._backoff = min(
                MAX_BACKOFF_SECONDS, max(2 * RETRY_SECONDS, 2 * self._backoff),
            )
            self._pause = self._backoff
            log.warning(
                "summons consumer backing off %.0fs: the bridge answered %s",
                self._backoff, outcome.bridge_code,
            )
            return
        if outcome.reached_bridge:
            self._backoff = 0.0
        self._pause = (
            RETRY_SECONDS if outcome.state == "staged" and self._occasion.mode == "live"
            else 0.0
        )

    async def recover(self) -> int:
        """Close every `claimed` row (-> `failed`) and `flushing` row (->
        `ambiguous`) older than `CLAIM_TIMEOUT`. Run at boot and at the top of
        every step. Never retried either way."""
        swept = await self._ledger.sweep_stale_claims(
            now=self._clock(), older_than=CLAIM_TIMEOUT,
        )
        for state, n in swept.items():
            if n:
                log.warning(
                    "summons sweep: %d row(s) left open by a dead process are "
                    "now %s (never retried: whether a comment went out is "
                    "unknown)", n, state,
                )
                self._metrics.inc(
                    "nora_summons_total", n, outcome=state, mode=self._occasion.mode,
                )
        return sum(swept.values())

    async def step(self, *, wait_seconds: float | None = RETRY_SECONDS) -> None:
        """One action: the sweep, then EITHER one staged flush OR one card
        (waiting up to `wait_seconds` for it)."""
        self._pause = 0.0
        await self.recover()
        staged = await self._ledger.awaiting_flush()
        if staged is not None:
            self._note(await self._occasion.flush_staged(staged))
            return
        card = await self._inbox.get(wait_seconds=wait_seconds)
        if card is None:
            return
        self._note(await self._occasion.run(card))

    async def _guarded(self, step: Callable[[], Awaitable[object]], what: str) -> None:
        """Log only error types because SQL tracebacks can include private parameters."""
        try:
            await step()
        except Exception as exc:  # noqa: BLE001 — a loop that must outlive any step
            log.error("summons %s failed (%s)", what, type(exc).__name__)
            self._metrics.inc("nora_errors_total", stage="summons_consumer")
            # A failing step must not become a hot loop.
            self._pause = RETRY_SECONDS

    async def run(self) -> None:
        log.info("summons consumer started (mode=%s)", self._occasion.mode)
        await self._guarded(self.recover, "boot recovery")
        while True:
            await self._guarded(self.step, "consumer step")
            if self._pause:
                await asyncio.sleep(self._pause)
