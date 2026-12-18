"""Wake admission policy and the claimed input to a reflection pass."""

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import Literal, Protocol, TypeAlias

from nora.domain.graph_stimuli import (
    PASSIVE_SOURCES,
    EmissionPolicy,
    GraphStimulus,
    SourceBrake,
    WakeDisposition,
)

WakeReason = Literal["settled", "strong_cue", "batch", "max_age", "clock"]
WakeBrake = (
    Literal["single_flight", "concurrency", "cooldown", "backoff", "empty", "waiting"]
    | SourceBrake
)
WakeFailure = Literal["error", "cancelled", "timeout", "bound", "room_busy"]
WAKE_CLOCK_KINDS = ("review_time", "valid_to", "deadline")
#: The rule of every stimulus no configured source rule names.
DEFAULT_RULE = "default"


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
    trigger_rule: str = DEFAULT_RULE
    source_brakes: tuple[tuple[str, SourceBrake], ...] = ()

    @property
    def pass_id(self) -> str:
        keys = sorted((s.kind, s.graph_id, s.occurrence) for s in self.stimuli)
        instant = self.claimed.astimezone(UTC).isoformat()
        identity = (self.group.unit, self.group.room, keys, instant)
        return f"wake:{hashlib.sha256(json.dumps(identity).encode()).hexdigest()}"


class WakePass(Protocol):
    async def run(self, claimed: WakeClaim) -> WakeOutcome: ...


@dataclass(frozen=True, slots=True)
class SourceWakeRule:
    """One source's wake cadence. An unset window or batch takes the unit's."""

    disposition: WakeDisposition = "urgent_capable"
    quiet_seconds: float | None = None
    batch_min: int | None = None
    max_age_seconds: float | None = None
    sweep_seconds: float | None = None
    source_cooldown_seconds: float = 0.0
    daily_wake_cap: int | None = None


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
    source_rules: Mapping[str, SourceWakeRule] = field(default_factory=dict)
    emission: EmissionPolicy = field(default_factory=EmissionPolicy)
    zone: tzinfo = UTC  # whose midnight resets a daily wake cap
    # A forecast resolves every pending stimulus at every instant; the few names repeat.
    _resolved: dict[tuple[str, str | None, str | None], tuple[str, SourceWakeRule]] = field(
        default_factory=dict, init=False, repr=False, compare=False,
    )

    def rule_for(
        self, source: str, platform: str | None = None, event_kind: str | None = None,
    ) -> tuple[str, SourceWakeRule]:
        """Resolve `source:platform:event_kind`, then its shorter prefixes, then the default."""
        key = source
        keys = [key]
        for part in (platform, event_kind):
            if part is None:
                break
            key = f"{key}:{part}"
            keys.append(key)
        name = next((key for key in reversed(keys) if key in self.source_rules), DEFAULT_RULE)
        rule = self.source_rules.get(name) or SourceWakeRule()
        if self.emission.disposition(source, platform, event_kind) == "ride_along":
            return name, replace(rule, disposition="ride_along")
        if source in PASSIVE_SOURCES and rule.disposition == "urgent_capable":
            return name, replace(rule, disposition="ordinary")
        return name, rule

    def rule_of(self, stimulus: GraphStimulus) -> tuple[str, SourceWakeRule]:
        name = (stimulus.policy_source, stimulus.platform, stimulus.event_kind)
        if (known := self._resolved.get(name)) is None:
            known = self._resolved[name] = self.rule_for(*name)
        return known

    def rides(self, stimulus: GraphStimulus) -> bool:
        """Whether it only joins a wake another stimulus starts."""
        return self.rule_of(stimulus)[1].disposition == "ride_along"

    def urgent(self, stimulus: GraphStimulus) -> bool:
        return stimulus.urgent and self.rule_of(stimulus)[1].disposition == "urgent_capable"

    def attempts(self, pending: Iterable[tuple[GraphStimulus, int]]) -> int:
        """Failed attempts that back the unit off: a ride-along's never do."""
        return max((n for s, n in pending if n and not self.rides(s)), default=0)


@dataclass(frozen=True, slots=True)
class RuleTriggers:
    """What one source rule has spent: closed wakes it triggered, read at one instant."""

    last_closed: datetime
    day: date  # in the policy's zone
    closed: int  # on that day


@dataclass(frozen=True, slots=True)
class WakeHistory:
    unit_in_flight: bool = False
    in_flight: int = 0
    latest_claim: datetime | None = None
    latest_closed_claim: datetime | None = None
    latest_settled: datetime | None = None
    # Keyed by room scope and rule: a direct room spends apart from its unit (None).
    triggers: Mapping[tuple[str | None, str], RuleTriggers] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class WakeDecision:
    reason: WakeReason | None = None
    brake: WakeBrake | None = None
    trigger_rule: str = DEFAULT_RULE
    # Every group ready to wake that its own cooldown or cap held back.
    source_brakes: tuple[tuple[str, SourceBrake], ...] = ()


def _backoff(policy: WakePolicy, attempts: int) -> float:
    return min(policy.backoff_max_seconds, policy.cooldown_seconds * 2 ** (attempts - 1))


def _unless_set(value: float | None, default: float) -> float:
    return default if value is None else value


def _wake_groups(
    stimuli: Iterable[GraphStimulus], policy: WakePolicy,
) -> dict[str, tuple[SourceWakeRule, list[GraphStimulus]]]:
    """Partition the stimuli that can start a wake by their source rule."""
    groups: dict[str, tuple[SourceWakeRule, list[GraphStimulus]]] = {}
    for stimulus in stimuli:
        key, rule = policy.rule_of(stimulus)
        if rule.disposition == "ride_along":
            continue
        groups.setdefault(key, (rule, []))[1].append(stimulus)
    return groups


def _trigger(
    group: Sequence[GraphStimulus], rule: SourceWakeRule, policy: WakePolicy, now: datetime,
) -> tuple[WakeReason, tuple[int, datetime]] | None:
    """Why one source group wakes, with its precedence: urgent, clock, then the earliest ready."""
    quiet = _unless_set(rule.quiet_seconds, policy.quiet_seconds)
    max_age = _unless_set(rule.max_age_seconds, policy.max_age_seconds)
    sweep = _unless_set(rule.sweep_seconds, policy.sweep_seconds)
    batch_min = policy.batch_min if rule.batch_min is None else rule.batch_min
    arrivals = sorted(s.eligible_at for s in group)
    newest, oldest = ((now - at).total_seconds() for at in (arrivals[-1], arrivals[0]))
    cues = [at for at in (s.eligible_at for s in group if policy.urgent(s))
            if (now - at).total_seconds() >= policy.cue_quiet_seconds]
    clocks = [s.eligible_at for s in group if s.kind in WAKE_CLOCK_KINDS]
    enough = len(group) >= batch_min or oldest > sweep
    reason: WakeReason
    if cues:
        reason = "strong_cue"
    elif enough and newest > quiet:
        reason = "settled"
    elif len(group) >= policy.batch_max:
        reason = "batch"
    elif enough and oldest > max_age:
        reason = "max_age"
    elif clocks:
        reason = "clock"
    else:
        return None
    if cues:
        return reason, (0, min(cues))
    if clocks:
        return reason, (1, min(clocks))
    gathered = arrivals[0] + timedelta(seconds=sweep)
    if len(group) >= batch_min:
        gathered = min(gathered, arrivals[batch_min - 1])
    ready = min(
        max(gathered, arrivals[-1] + timedelta(seconds=quiet)),
        max(gathered, arrivals[0] + timedelta(seconds=max_age)),
    )
    if len(group) >= policy.batch_max:
        ready = min(ready, arrivals[policy.batch_max - 1])
    return reason, (2, ready)


def _source_brake(
    rule: SourceWakeRule, spent: RuleTriggers | None, policy: WakePolicy, now: datetime,
) -> SourceBrake | None:
    if spent is None:
        return None
    if now - spent.last_closed < timedelta(seconds=rule.source_cooldown_seconds):
        return "source_cooldown"
    if (rule.daily_wake_cap is not None and spent.closed >= rule.daily_wake_cap
            and now.astimezone(policy.zone).date() == spent.day):
        return "daily_wake_cap"
    return None


def decide_wake(
    eligible: Sequence[GraphStimulus], history: WakeHistory, now: datetime,
    policy: WakePolicy, *, attempts: int, room: str | None = None,
) -> WakeDecision:
    """Decide for one room scope: the unit's brakes, then each source group on its own."""
    groups = _wake_groups(eligible, policy)
    if not groups:
        return WakeDecision(brake="empty")
    if history.unit_in_flight:
        return WakeDecision(brake="single_flight")
    if history.in_flight >= policy.max_concurrent_sessions:
        return WakeDecision(brake="concurrency")
    if history.latest_settled is not None:
        elapsed = now - history.latest_settled
        if elapsed < timedelta(seconds=policy.cooldown_seconds):
            return WakeDecision(brake="cooldown")
        if attempts and elapsed.total_seconds() < _backoff(policy, attempts):
            return WakeDecision(brake="backoff")
    admitted: list[tuple[tuple[int, datetime], str, WakeReason]] = []
    held: list[tuple[str, SourceBrake]] = []
    for key, (rule, group) in sorted(groups.items()):
        if (trigger := _trigger(group, rule, policy, now)) is None:
            continue
        if brake := _source_brake(rule, history.triggers.get((room, key)), policy, now):
            held.append((key, brake))
        else:
            reason, precedence = trigger
            admitted.append((precedence, key, reason))
    if not admitted:
        return WakeDecision(brake=held[0][1] if held else "waiting", source_brakes=tuple(held))
    _, key, reason = min(admitted)
    return WakeDecision(reason, trigger_rule=key, source_brakes=tuple(held))


def claim_batch(
    eligible: Sequence[GraphStimulus], policy: WakePolicy, trigger_rule: str,
) -> tuple[GraphStimulus, ...]:
    """Take the triggering group first, then the rest, each oldest first; keep arrival order.

    `eligible` is in arrival order.
    """
    keys = [policy.rule_of(s) for s in eligible]
    triggering = [key == trigger_rule and rule.disposition != "ride_along" for key, rule in keys]
    order = sorted(range(len(eligible)), key=lambda i: not triggering[i])
    return tuple(eligible[i] for i in sorted(order[:policy.batch_max]))


def _after(seconds: float, *, strictly: bool) -> timedelta:
    """The shortest whole-microsecond wait that reaches, or strictly passes, `seconds`."""
    wait = timedelta(seconds=seconds)
    reached = wait.total_seconds() > seconds if strictly else wait.total_seconds() >= seconds
    return wait if reached else wait + _QUANTUM


_QUANTUM = timedelta(microseconds=1)


def _admission_instants(
    pending: Sequence[tuple[GraphStimulus, int]], history: WakeHistory, now: datetime,
    policy: WakePolicy, room: str | None,
) -> set[datetime]:
    """The instants at which an input to `decide_wake` can change."""
    instants = {now}
    settled = history.latest_settled
    if settled is not None:
        instants.add(settled + timedelta(seconds=policy.cooldown_seconds))
    rules: dict[str, SourceWakeRule] = {}
    for stimulus, attempts in pending:
        at = stimulus.eligible_at
        instants.add(at)
        key, rule = policy.rule_of(stimulus)
        if rule.disposition == "ride_along":
            continue
        rules[key] = rule
        if policy.urgent(stimulus):
            instants.add(at + _after(policy.cue_quiet_seconds, strictly=False))
        for delay in (
            _unless_set(rule.quiet_seconds, policy.quiet_seconds),
            _unless_set(rule.max_age_seconds, policy.max_age_seconds),
            _unless_set(rule.sweep_seconds, policy.sweep_seconds),
        ):
            instants.add(at + _after(delay, strictly=True))
        if settled is not None and attempts:
            instants.add(settled + _after(_backoff(policy, attempts), strictly=False))
    for key, rule in rules.items():
        if (spent := history.triggers.get((room, key))) is None:
            continue
        instants.add(spent.last_closed + timedelta(seconds=rule.source_cooldown_seconds))
        if rule.daily_wake_cap is not None:
            midnight = datetime.combine(spent.day + timedelta(days=1), time(), policy.zone)
            instants.add(midnight.astimezone(UTC))
    return instants


def next_wake(
    pending: Sequence[tuple[GraphStimulus, int]], history: WakeHistory, now: datetime,
    policy: WakePolicy, *, target: str | None, room: str | None = None,
) -> tuple[datetime, str] | None:
    """Find the first admission of a batch, one holding the target when given.

    `pending` is in arrival order.
    """
    if history.unit_in_flight or history.in_flight >= policy.max_concurrent_sessions:
        return None

    def decide(at: datetime) -> tuple[WakeDecision, tuple[GraphStimulus, ...]]:
        batch = tuple((s, n) for s, n in pending if s.eligible_at <= at)
        eligible = tuple(s for s, _ in batch)
        return decide_wake(
            eligible, history, at, policy, attempts=policy.attempts(batch), room=room,
        ), eligible

    for at in sorted(_admission_instants(pending, history, now, policy, room)):
        if at < now:
            continue
        decision, eligible = decide(at)
        if decision.reason is None:
            continue
        if target is not None and not any(
            s.graph_id == target for s in claim_batch(eligible, policy, decision.trigger_rule)
        ):
            continue
        if at == now:
            return at, decision.reason
        prior, _ = decide(at - _QUANTUM)
        if prior.brake in ("cooldown", "backoff"):
            return at, prior.brake
        return at, dict(prior.source_brakes).get(decision.trigger_rule, decision.reason)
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
