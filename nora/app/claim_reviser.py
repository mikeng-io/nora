"""Give stored claims their missing parts, one batch at a time, while no reflection pass runs."""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from time import monotonic
from zoneinfo import ZoneInfo

from nora.domain.usage import usage_of_unit
from nora.memory import (
    AskedToRevise,
    ClaimsToRevise,
    ClaimToRevise,
    RevisionReport,
    batches,
    revise_batch,
)
from nora.obs.metrics import Metrics
from nora.obs.tracing import TRACE_KIND, annotate, failed, root_span

log = logging.getLogger(__name__)

#: How many due claims one look reads, so that a batch of the same readers comes out full.
_LOOK = 200
#: The wait when no claim is due, and the longest one while no call goes through.
_IDLE_SECONDS, _BACKOFF_MAX_SECONDS = 600.0, 3600.0


class ClaimReviser:
    yields = True  # its calls use the model of the passes

    def __init__(
        self, claims: ClaimsToRevise, asked: AskedToRevise, screen: Callable[[str], str | None],
        metrics: Metrics, *, language: Callable[[str, str | None], Awaitable[str]],
        zone: ZoneInfo, pause_seconds: float, mono: Callable[[], float] = monotonic,
    ) -> None:
        self._claims, self._asked, self._screen = claims, asked, screen
        self._metrics, self._pause, self._mono = metrics, pause_seconds, mono
        self._language, self._zone = language, zone
        self._task: asyncio.Task[None] | None = None
        self._not_before = 0.0
        self._failed = 0

    def poll(self) -> None:
        """Start one batch, unless one runs or the pause after the last is not over."""
        if self._task is None and self._mono() >= self._not_before:
            self._task = asyncio.create_task(self._look())

    def cancel(self) -> None:
        if self._task is not None:
            self._task.cancel()

    async def drain(self) -> None:
        if self._task is not None:
            await asyncio.gather(self._task, return_exceptions=True)

    async def _look(self) -> None:
        wait = _IDLE_SECONDS
        try:
            work = batches(await self._claims.to_revise(_LOOK))
            if work:
                answered = await self._revise(work[0])
                self._failed = 0 if answered else self._failed + 1
                wait = min(self._pause * 2 ** min(self._failed, 10),
                           max(_BACKOFF_MAX_SECONDS, self._pause))
        except Exception:
            log.exception("claim reviser failed")
        finally:
            self._not_before = self._mono() + wait
            self._task = None

    async def _revise(self, batch: Sequence[ClaimToRevise]) -> bool:
        report = RevisionReport(applied=True)
        with root_span("claim_reviser", links=(), parent=None, **{
            TRACE_KIND: "generation", "nora.loop": "reflection",
            "nora.pass_kind": "claim_reviser", "nora.unit": batch[0].unit,
            "nora.reviser.claims": len(batch),
        }):
            try:
                # A room that any of them came from may be a private one.
                roomless = not any(claim.room or claim.rooms for claim in batch)
                with usage_of_unit(batch[0].unit if roomless else None):
                    return await revise_batch(
                        self._claims, self._asked, self._screen, batch, report, zone=self._zone,
                        language=await self._language(batch[0].unit, batch[0].room))
            finally:
                self._count(report)
                annotate(**{
                    "nora.reviser.filled": report.filled, "nora.reviser.left": report.left,
                    "nora.reviser.calls": report.calls,
                    "nora.reviser.failed_calls": report.failed_calls,
                })
                if report.failed_calls:
                    failed("model_call_failed")

    def _count(self, report: RevisionReport) -> None:
        self._metrics.inc("nora_claim_reviser_claims_total", report.filled, outcome="filled")
        self._metrics.inc("nora_claim_reviser_claims_total", report.left, outcome="left")
        self._metrics.inc("nora_claim_reviser_calls_total", report.calls - report.failed_calls,
                          outcome="ok")
        self._metrics.inc("nora_claim_reviser_calls_total", report.failed_calls, outcome="failed")
        self._metrics.inc("nora_claim_reviser_tokens_total", report.input_tokens, direction="in")
        self._metrics.inc("nora_claim_reviser_tokens_total", report.output_tokens, direction="out")
        self._metrics.inc("nora_claim_attribute_unknown_total", report.unknown_attributes,
                          writer="reviser")
