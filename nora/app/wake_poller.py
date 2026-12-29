"""Admit reflection passes on a clock without running their models in the poll loop."""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, timedelta
from time import monotonic
from typing import Protocol, TypeVar
from zoneinfo import ZoneInfo

from nora.app.loop_nudges import LoopNudges
from nora.config import CognitionConfig
from nora.domain.graph_stimuli import EmissionPolicy
from nora.domain.room_hold import CURRENT_HOLD, HoldLost, RoomHolds
from nora.domain.work_nudges import WorkKind, send_nudge
from nora.engagement.slots import RoomHold
from nora.memory import (
    SourceWakeRule,
    WakeClaim,
    WakeClosed,
    WakeFailed,
    WakeGroup,
    WakeOutcome,
    WakePass,
    WakePolicy,
    WindowStep,
    wake_lane,
)
from nora.obs.logging import bind_tag_id, clear_tag_id
from nora.obs.metrics import Metrics
from nora.obs.tracing import TRACE_KIND, annotate, failed, root_span

log = logging.getLogger(__name__)


def wake_policy(config: CognitionConfig) -> WakePolicy:
    """The one policy live waking and replay both evaluate."""
    return WakePolicy(
        config.quiet_seconds, config.cue_quiet_seconds, config.batch_max,
        config.max_age_seconds, config.cooldown_seconds,
        config.max_concurrent_sessions, config.backoff_max_seconds,
        config.batch_min, config.sweep_seconds,
        source_rules={
            key: SourceWakeRule(**rule.model_dump()) for key, rule in config.wake.sources.items()
        },
        emission=EmissionPolicy(config.wake.emission), zone=ZoneInfo(config.timezone),
    )


class WakeClaimStore(Protocol):
    async def groups(
        self, now: datetime, policy: WakePolicy,
    ) -> tuple[tuple[WakeGroup, ...], int]: ...
    async def recover(
        self, now: datetime, bound: timedelta, running: frozenset[str] = frozenset(),
        unit: str | None = None,
    ) -> None: ...
    async def claim(
        self, group: WakeGroup, now: datetime, policy: WakePolicy,
    ) -> WakeClaim | None: ...
    async def settle(self, claim: WakeClaim, outcome: WakeOutcome, now: datetime) -> int: ...
    async def advance_to_admission(
        self, unit: str, target: str, clock: Callable[[], datetime], policy: WakePolicy,
        advance: Callable[[datetime, str], None],
    ) -> bool: ...
    async def next_window_step(
        self, unit: str, now: datetime, until: datetime, policy: WakePolicy, *,
        ignore_parked: frozenset[tuple[str, str, str]] = frozenset(),
        claim_until: datetime | None = None,
    ) -> WindowStep: ...
    async def next_look(
        self, unit: str, now: datetime, policy: WakePolicy, bound: timedelta,
    ) -> datetime | None: ...


class ScheduledReview(Protocol):
    def poll(self, now: datetime, only: str | None = None) -> None: ...
    def cancel(self) -> None: ...
    async def drain(self) -> None: ...


class Upkeep(Protocol):
    #: Whether it gives way to a reflection pass that runs or waits.
    yields: bool

    def poll(self) -> None: ...
    def cancel(self) -> None: ...
    async def drain(self) -> None: ...


_S = TypeVar("_S", bound=WakeClaimStore)


class WakePoller:
    def __init__(
        self, store: WakeClaimStore, runner: WakePass,
        metrics: Metrics, clock: Callable[[], datetime], *, config: CognitionConfig,
        review: ScheduledReview | None = None, upkeep: Sequence[Upkeep] = (),
        mono: Callable[[], float] = monotonic,
        startup_grace_seconds: float | None = None, holds: RoomHolds | None = None,
        nudges: LoopNudges | None = None,
        after: Callable[[WakeClaim, WakeClosed], Awaitable[None]] | None = None,
    ) -> None:
        self._after = after
        self._nudges = nudges or LoopNudges(clock)
        self._pause = self._nudges.pause(WorkKind.REFLECTION)
        self._turned_away: set[str] = set()  # units that found no place while passes ran
        self._store = store
        self._holds = holds
        self._runner = runner
        self._metrics = metrics
        self._clock = clock
        self._review = review
        self._upkeep = tuple(upkeep)
        self._mono = mono
        self._tick_seconds = config.tick_seconds
        self._timeout = config.session_timeout_seconds
        self._admission = wake_policy(config)
        self._running: dict[str, asyncio.Task[None]] = {}
        self._passes: dict[str, str] = {}
        default_grace = max(120.0, 2.0 * config.tick_seconds)
        self._startup_grace = max(
            0.0, default_grace if startup_grace_seconds is None else startup_grace_seconds,
        )
        self._started_at: float | None = None
        self._last_poll: float | None = None

    def _poll_age(self) -> float:
        if self._last_poll is not None:
            return max(0.0, self._mono() - self._last_poll)
        if self._started_at is None:
            return 0.0
        return max(0.0, self._mono() - self._started_at - self._startup_grace)

    async def run(self) -> None:
        self._started_at = self._mono()
        self._metrics.gauge_function("nora_wake_last_poll_age_seconds", self._poll_age)
        try:
            while True:
                try:
                    await self.poll()
                except Exception:
                    log.exception("Wake poll failed")
                await self._pause.sleep(self._tick_seconds)
        finally:
            await self.stop()

    async def stop(self) -> None:
        """End the passes under way, which settles what they hold for a later one."""
        if self._review is not None:
            self._review.cancel()
        for job in self._upkeep:
            job.cancel()
        for task in self._running.values():
            task.cancel()
        await self.drain()

    async def drain(self) -> None:
        await asyncio.gather(*self._running.values(), return_exceptions=True)
        if self._review is not None:
            await self._review.drain()
        for job in self._upkeep:
            await job.drain()

    async def recover(self) -> None:
        await self._recover_at(self._clock())

    async def advance_to_admission(
        self, unit: str, target: str, clock: Callable[[], datetime],
        advance: Callable[[datetime, str], None],
    ) -> bool:
        return await self._store.advance_to_admission(unit, target, clock, self._admission, advance)

    async def next_window_step(
        self, unit: str, now: datetime, until: datetime, *,
        ignore_parked: frozenset[tuple[str, str, str]] = frozenset(),
        claim_until: datetime | None = None,
    ) -> WindowStep:
        return await self._store.next_window_step(
            unit, now, until, self._admission,
            ignore_parked=ignore_parked, claim_until=claim_until,
        )

    async def next_review_step(
        self, unit: str, now: datetime, until: datetime,
    ) -> tuple[datetime, str] | None:
        if self._review is None:
            return None
        fn = getattr(self._review, "next_admission", None)
        if fn is None:
            return None
        step: tuple[datetime, str] | None = await fn(unit, now, until)
        return step

    async def left(self, unit: str) -> datetime | None:
        """When what `unit` still waits for can be taken; None when it waits for nothing. A review
        is not told: `review` is asked for by whoever keeps a clock."""
        now = self._clock()
        at = await self._store.next_look(
            unit, now, self._admission, timedelta(seconds=self._timeout))
        if at is None:
            return None
        # Due already and not taken: a place, the unit's hold or a retry is awaited at this pace.
        return at if at > now else now + timedelta(seconds=self._tick_seconds)

    def wrap_store(self, wrap: Callable[[WakeClaimStore], _S]) -> _S:
        """Let a non-production driver decorate how claims settle; production never calls it."""
        wrapped = wrap(self._store)
        self._store = wrapped
        return wrapped

    async def _recover_at(self, now: datetime, unit: str | None = None) -> None:
        # A pass this process is still running is never stale: a moved semantic clock would
        # otherwise release it mid-run and let a second pass claim the same stimuli. A poll
        # scoped to one unit recovers only that unit's claims.
        await self._store.recover(
            now, timedelta(seconds=self._timeout), frozenset(self._passes.values()), unit)

    def review(self, unit: str | None = None) -> None:
        """Start the reviews that are due, of one unit or of all."""
        if self._review is not None:
            self._review.poll(self._clock(), unit)

    async def poll(self, unit: str | None = None, *, reviews: bool = True) -> None:
        """Claim and start due wakes; `unit` limits it to one unit's groups and reviews."""
        if reviews:
            self.review(unit)
        await self._recover_at(self._clock(), unit)
        # The clock is read anew after each wait: a unit put back meanwhile is after an older time.
        groups, unplaced = await self._store.groups(self._clock(), self._admission)
        groups = tuple(g for g in groups if unit is None or g.unit == unit)
        if unplaced:
            self._metrics.inc("nora_errors_total", value=unplaced, stage="wake_unplaced_room")
        for group in groups:
            lane = wake_lane(group.unit)
            if lane in self._running:
                self._metrics.inc("nora_cognition_wake_brakes_total", brake="single_flight")
                continue
            if len(self._running) >= self._admission.max_concurrent_sessions:
                self._metrics.inc("nora_cognition_wake_brakes_total", brake="concurrency")
                self._turned_away.add(group.unit)
                continue
            hold = await self._hold(lane)
            if hold is None:
                self._ask_again(group.unit)
                continue
            try:
                claim = await self._store.claim(group, self._clock(), self._admission)
            except BaseException:
                await hold.release()
                raise
            if claim is None:
                await hold.release()
                continue
            self._record_claim(claim)
            self._passes[lane] = claim.pass_id
            self._running[lane] = asyncio.create_task(self._pass(claim, hold))
        idle = not groups and not self._running
        for job in self._upkeep if unit is None else ():
            if idle or not job.yields:
                job.poll()
        self._last_poll = self._mono()

    async def _hold(self, lane: str) -> RoomHold | None:
        """Hold the unit for one pass, shared by every process; None leaves it for the next poll."""
        hold = RoomHold(lane, self._holds)
        try:
            taken = await hold.take(None)
        except Exception as exc:  # noqa: BLE001 — an unreadable hold is unknown, never free
            log.warning("unit hold take failed (%s)", type(exc).__name__)
            return None
        if not taken:
            self._metrics.inc("nora_cognition_wake_brakes_total", brake="single_flight")
            return None
        return hold

    def _record_claim(self, claim: WakeClaim) -> None:
        self._metrics.inc("nora_cognition_wake_total", reason=claim.reason, mode="live",
                          trigger_rule=claim.trigger_rule)
        for stimulus in claim.stimuli:
            cue = stimulus.cues[0] if stimulus.cues else "none"
            self._metrics.inc("nora_stimulus_total", kind=stimulus.kind, cue=cue)

    async def _pass(self, claim: WakeClaim, hold: RoomHold) -> None:
        pass_id = claim.pass_id
        bind_tag_id(pass_id)
        try:
            with root_span(
                "wake", links=(), parent=None, **{
                    TRACE_KIND: "generation", "nora.loop": "reflection",
                    "nora.pass_kind": "wake", "nora.pass_id": pass_id,
                    "nora.tag_id": pass_id, "nora.unit": claim.group.unit,
                    "nora.wake.reason": claim.reason, "nora.wake.stimuli": len(claim.stimuli),
                    "nora.wake.trigger_rule": claim.trigger_rule,
                    "nora.wake.source_brakes": ", ".join(
                        f"{rule}={brake}" for rule, brake in claim.source_brakes
                    ),
                },
            ):
                await self._run_and_settle(claim, hold)
        except Exception:
            log.exception("Wake settlement failed")
        finally:
            clear_tag_id()
            self._running.pop(wake_lane(claim.group.unit))
            self._passes.pop(wake_lane(claim.group.unit), None)
            await hold.release()
            self._place_freed(claim.group.unit)

    def _place_freed(self, unit: str) -> None:
        """Units that waited for a place look now; the unit just served, at this loop's own pace."""
        waiting, self._turned_away = self._turned_away, set()
        for other in sorted(waiting):
            send_nudge(self._nudges, WorkKind.REFLECTION, other)
        self._ask_again(unit)

    def _ask_again(self, unit: str) -> None:
        send_nudge(self._nudges, WorkKind.REFLECTION, unit,
                   self._clock() + timedelta(seconds=self._tick_seconds))

    async def _run_and_settle(self, claim: WakeClaim, hold: RoomHold) -> None:
        started = monotonic()
        outcome: WakeOutcome = WakeFailed("cancelled")
        try:
            async with asyncio.timeout(self._timeout):
                outcome = await hold.run(self._run(claim))
        except TimeoutError:
            outcome = WakeFailed("timeout")
        except HoldLost:
            log.warning("wake stopped: the unit's hold was lost")
        except Exception:
            log.exception("Wake pass failed")
            outcome = WakeFailed("error")
        finally:
            label = outcome.cause if outcome.state == "failed" else "closed"
            annotate(**{"nora.outcome": label})
            if outcome.state == "failed":
                failed(label)
            self._metrics.inc("nora_cognition_wake_outcomes_total", outcome=label)
            self._metrics.observe("nora_cognition_wake_seconds", monotonic() - started)
            parked = await self._store.settle(claim, outcome, self._clock())
            if parked:
                self._metrics.inc("nora_wake_stimulus_parked_total", value=parked)
        if self._after is not None and isinstance(outcome, WakeClosed):
            await self._after(claim, outcome)

    async def _run(self, claim: WakeClaim) -> WakeOutcome:
        CURRENT_HOLD.set(None)  # a unit's hold confirms no message; only a room's does
        return await self._runner.run(claim)
