"""Claim due intentions after acquiring the destination's engagement slot."""

import logging
from collections.abc import Callable, Collection
from datetime import datetime, timedelta
from math import inf
from time import monotonic
from typing import Protocol

from nora.access import IdentityAccess
from nora.app.loop_nudges import LoopNudges
from nora.domain.models import ConversationTarget
from nora.domain.work_nudges import WorkKind, send_nudge
from nora.engagement.slot_keys import resolve_slot_room
from nora.engagement.slots import ConversationSlots
from nora.memory import DueIntention, OpenClaim, ProactiveClaim
from nora.obs.metrics import Metrics
from nora.policy import Policy

log = logging.getLogger(__name__)


class ClaimStore(Protocol):
    async def recover(self, now: datetime, bound: timedelta) -> None: ...
    async def due_intentions(self, now: datetime) -> tuple[DueIntention, ...]: ...
    async def open_claims(self, unit: str) -> tuple[OpenClaim, ...]: ...
    async def claim(self, due: DueIntention, now: datetime) -> ProactiveClaim | None: ...
    async def settle(
        self, claim: ProactiveClaim, now: datetime, *, lost: int = 0, room: str | None = None,
    ) -> str | None: ...


class ProactivePass(Protocol):
    async def run(self, claim: ProactiveClaim, target: ConversationTarget | None) -> None: ...


class ProactiveLanding:
    def __init__(self, policy: Policy, access: IdentityAccess, platforms: Collection[str]) -> None:
        self._policy = policy
        self._access = access
        self._platforms = platforms

    async def resolve(self, due: DueIntention) -> ConversationTarget | None:
        if due.origin_room is not None:
            candidate = resolve_slot_room(self._policy.rooms(), due.origin_room, unit=due.unit)
            if candidate is None:
                return None
            direct = not candidate.ids.isdisjoint(
                await self._access.direct_addresses(candidate.platform),
            )
            return ConversationTarget(candidate.platform, candidate.primary_id,
                                      "dm" if direct else "group")
        for platform in sorted(self._platforms):
            target = await self._access.direct_target(platform, due.owed_to)
            if target is not None:
                conversation = self._policy.conversation(platform, target.conversation_id)
                if conversation is not None and conversation.unit == due.unit:
                    return target
        return None


class ProactivePoller:
    def __init__(
        self, store: ClaimStore, slots: ConversationSlots, landing: ProactiveLanding,
        proactive: ProactivePass, clock: Callable[[], datetime], *,
        tick_seconds: float, timeout_seconds: float, metrics: Metrics | None = None,
        mono: Callable[[], float] = monotonic,
        startup_grace_seconds: float | None = None, nudges: LoopNudges | None = None,
    ) -> None:
        self._nudges = nudges or LoopNudges(clock)
        self._pause = self._nudges.pause(WorkKind.REMINDER)
        # When the look that last tried each occurrence ended, so a nudge never retries one sooner.
        self._tried: dict[tuple[str, str, str], float] = {}
        self._store = store
        self._slots = slots
        self._landing = landing
        self._proactive = proactive
        self._clock = clock
        self._tick_seconds = tick_seconds
        self._bound = timedelta(seconds=timeout_seconds)
        self._metrics = metrics
        self._mono = mono
        default_grace = max(120.0, 2.0 * tick_seconds)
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
        if self._metrics is not None:
            self._metrics.gauge_function("nora_proactive_last_tick_age_seconds", self._poll_age)
        while True:
            try:
                await self.poll(paced=True)
            except Exception:
                log.exception("Proactive poll failed")
            await self._pause.sleep(self._tick_seconds)

    async def left(self, unit: str) -> datetime | None:
        """When what `unit` still owes can be tried: at this loop's pace, or once a claim whose
        pass ended without settling it is free again. None when it owes nothing."""
        now, tick = self._clock(), timedelta(seconds=self._tick_seconds)
        claims = await self._store.open_claims(unit)
        tried = {(claim.intention, claim.occurrence): claim.released for claim in claims}
        times = [claim.claimed + self._bound for claim in claims if claim.released is None]
        times += [(tried.get((due.intention, due.occurrence)) or now) + tick
                  for due in await self._store.due_intentions(now) if due.unit == unit]
        return min(times, default=None)

    async def look(self, unit: str) -> None:
        """One look for `unit` by a process that may have made none before: what any process tried
        within the last tick rests, as it does in this loop."""
        now, mono = self._clock(), self._mono()
        for claim in await self._store.open_claims(unit):
            if claim.released is not None:
                self._tried[unit, claim.intention, claim.occurrence] = (
                    mono - (now - claim.released).total_seconds())
        await self.poll(unit=unit, paced=True)

    async def poll(
        self, *, intention: str | None = None, unit: str | None = None, paced: bool = False,
    ) -> None:
        """Fire what is due. A `paced` look leaves an occurrence tried within the last tick."""
        now = self._clock()
        since = self._mono() - self._tick_seconds
        self._tried = {key: at for key, at in self._tried.items() if at > since}
        await self._store.recover(now, self._bound)
        waiting = await self._store.due_intentions(now)
        for due in waiting:
            if intention is not None and due.intention != intention:
                continue
            if unit is not None and due.unit != unit:
                continue
            if paced and (due.unit, due.intention, due.occurrence) in self._tried:
                continue
            try:
                await self._process(due)
            except Exception:
                log.exception("Proactive occurrence failed")
            self._last_poll = self._mono()
        ended = self._last_poll = self._mono()
        self._tried = {key: min(at, ended) for key, at in self._tried.items()}
        if waiting:
            # Once a look, after its last pass: one ask for each would start looks in between.
            rest = min((at + self._tick_seconds - ended for at in self._tried.values()),
                       default=self._tick_seconds)
            send_nudge(self._nudges, WorkKind.REMINDER, waiting[0].unit,
                       self._clock() + timedelta(seconds=rest))

    async def _process(self, due: DueIntention) -> None:
        target = await self._landing.resolve(due)
        if target is None:
            await self._fire(due, target)
            return
        key = (target.platform, target.conversation_id)
        hold = await self._slots.try_acquire(key)
        if hold is None:
            return
        try:
            await hold.run(self._fire(due, target))
        finally:
            await self._slots.release_and_dispatch(key)

    async def _fire(self, due: DueIntention, target: ConversationTarget | None) -> None:
        claim = await self._store.claim(due, self._clock())
        if claim is None:
            return
        self._tried[due.unit, due.intention, due.occurrence] = inf  # until this look ends
        await self._proactive.run(claim, target)
