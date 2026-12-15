"""Wake admission policy and the claimed input to a reflection pass."""

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol, TypeAlias

from nora.domain.graph_stimuli import GraphStimulus

WakeReason = Literal["settled", "strong_cue", "batch", "max_age", "clock"]
WakeBrake = Literal["single_flight", "concurrency", "cooldown", "backoff", "empty", "waiting"]
WakeFailure = Literal["error", "cancelled", "timeout", "bound", "room_busy"]
WAKE_CLOCK_KINDS = ("review_time", "valid_to", "deadline")


@dataclass(frozen=True, slots=True)
class WakeClosed:
    state: Literal["closed"] = "closed"
    observed: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class WakeFailed:
    cause: WakeFailure
    state: Literal["failed"] = "failed"


WakeOutcome: TypeAlias = WakeClosed | WakeFailed


@dataclass(frozen=True, slots=True)
class WakeGroup:
    unit: str
    room: str | None


@dataclass(frozen=True, slots=True)
class WakeClaim:
    group: WakeGroup
    stimuli: tuple[GraphStimulus, ...]
    claimed: datetime
    reason: WakeReason

    @property
    def pass_id(self) -> str:
        keys = sorted((s.kind, s.graph_id, s.occurrence) for s in self.stimuli)
        instant = self.claimed.astimezone(UTC).isoformat()
        identity = (self.group.unit, self.group.room, keys, instant)
        return f"wake:{hashlib.sha256(json.dumps(identity).encode()).hexdigest()}"


class WakePass(Protocol):
    async def run(self, claimed: WakeClaim) -> WakeOutcome: ...


@dataclass(frozen=True, slots=True)
class WakePolicy:
    quiet_seconds: float
    cue_quiet_seconds: float
    batch_max: int
    max_age_seconds: float
    cooldown_seconds: float
    max_concurrent_sessions: int
    backoff_max_seconds: float
    batch_min: int = 1  # fewer waiting items than this wait for more, a cue or the sweep
    sweep_seconds: float = 86_400.0  # a small batch waits at most this long


@dataclass(frozen=True, slots=True)
class WakeHistory:
    unit_in_flight: bool = False
    in_flight: int = 0
    latest_claim: datetime | None = None
    latest_closed_claim: datetime | None = None
    latest_settled: datetime | None = None


@dataclass(frozen=True, slots=True)
class WakeDecision:
    reason: WakeReason | None = None
    brake: WakeBrake | None = None


def _backoff(policy: WakePolicy, attempts: int) -> float:
    return min(policy.backoff_max_seconds, policy.cooldown_seconds * 2 ** (attempts - 1))


def decide_wake(
    eligible: Sequence[GraphStimulus], history: WakeHistory, now: datetime,
    policy: WakePolicy, *, attempts: int,
) -> WakeDecision:
    eligible = tuple(s for s in eligible if s.kind != "aggregate_crossing")
    if not eligible:
        return WakeDecision(brake="empty")
    if history.unit_in_flight:
        return WakeDecision(brake="single_flight")
    if history.in_flight >= policy.max_concurrent_sessions:
        return WakeDecision(brake="concurrency")
    ages = tuple((now - stimulus.eligible_at).total_seconds() for stimulus in eligible)
    cue = any(s.kind == "strong_cue" and age > policy.cue_quiet_seconds
              for s, age in zip(eligible, ages, strict=True))
    if history.latest_settled is not None:
        elapsed = now - history.latest_settled
        can_cut = cue and history.latest_closed_claim is not None and (
            history.latest_closed_claim == history.latest_claim
        )
        if elapsed < timedelta(seconds=policy.cooldown_seconds) and not can_cut:
            return WakeDecision(brake="cooldown")
        if attempts:
            backoff = _backoff(policy, attempts)
            if elapsed.total_seconds() < backoff:
                return WakeDecision(brake="backoff")
    if cue:
        return WakeDecision(reason="strong_cue")
    enough = len(eligible) >= policy.batch_min or max(ages) > policy.sweep_seconds
    if enough and min(ages) > policy.quiet_seconds:
        return WakeDecision(reason="settled")
    if len(eligible) >= policy.batch_max:
        return WakeDecision(reason="batch")
    if enough and max(ages) > policy.max_age_seconds:
        return WakeDecision(reason="max_age")
    if any(s.kind in WAKE_CLOCK_KINDS for s in eligible):
        return WakeDecision(reason="clock")
    return WakeDecision(brake="waiting")


def next_wake(
    pending: Sequence[tuple[GraphStimulus, int]], history: WakeHistory, now: datetime,
    policy: WakePolicy, *, target: str | None,
) -> tuple[datetime, str] | None:
    """Find the first admission in claim order, requiring the target when given."""
    if history.unit_in_flight or history.in_flight >= policy.max_concurrent_sessions:
        return None
    # These are the instants at which the inputs to decide_wake can change.
    candidates = {now}
    quantum = timedelta(microseconds=1)
    settled = history.latest_settled
    if settled is not None:
        candidates.add(settled + timedelta(seconds=policy.cooldown_seconds))
    for stimulus, attempts in pending:
        at = stimulus.eligible_at
        candidates.add(at)
        if stimulus.kind == "aggregate_crossing":
            continue
        delays: tuple[float, ...] = (
            policy.quiet_seconds, policy.max_age_seconds, policy.sweep_seconds,
        )
        if stimulus.kind == "strong_cue":
            delays += (policy.cue_quiet_seconds,)
        for delay in delays:
            elapsed = timedelta(seconds=delay)
            if elapsed.total_seconds() <= delay:
                elapsed += quantum
            candidates.add(at + elapsed)
        if settled is not None and attempts:
            backoff = _backoff(policy, attempts)
            elapsed = timedelta(seconds=backoff)
            if elapsed.total_seconds() < backoff:
                elapsed += quantum
            candidates.add(settled + elapsed)
    for at in sorted(candidate for candidate in candidates if candidate >= now):
        batch = tuple((s, attempts) for s, attempts in pending if s.eligible_at <= at)
        if target is not None and not any(
            s.graph_id == target for s, _ in batch[:policy.batch_max]
        ):
            continue
        eligible = tuple((s, n) for s, n in batch if s.kind != "aggregate_crossing")
        decision = decide_wake(
            tuple(s for s, _ in eligible), history, at, policy,
            attempts=max((attempts for _, attempts in eligible), default=0),
        )
        if decision.reason is not None:
            if at == now:
                return at, decision.reason
            prior = at - quantum
            earlier = tuple((s, n) for s, n in eligible if s.eligible_at <= prior)
            brake = decide_wake(
                tuple(s for s, _ in earlier), history, prior, policy,
                attempts=max((attempts for _, attempts in earlier), default=0),
            ).brake
            rule = brake if brake in ("cooldown", "backoff") else decision.reason
            return at, rule
    return None


NotObservable = Literal[
    "operator_exposure", "outside_reading_scope",
    "revoked",
]


@dataclass(frozen=True, slots=True)
class ReplayItem:
    graph_id: str
    source: str
    clock: datetime
    origin: str | None
    stimulus: GraphStimulus | None = None


@dataclass(frozen=True, slots=True)
class ReplayCoverage:
    pending: tuple[tuple[ReplayItem, str | None], ...]
    not_observable: dict[str, NotObservable]
    unavailable_inputs: dict[str, int] = field(default_factory=dict)
    # Unprovable inputs outside the replay's bounds: reported, never a reason to stop.
    unavailable_outside: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class WindowStep:
    """Next real wake or clock-publication admission inside a bounded unit window."""

    status: Literal["advance", "busy", "done", "parked", "stranded", "unplaced"]
    at: datetime | None = None
    rule: str | None = None
    unclaimed_context: int = 0
