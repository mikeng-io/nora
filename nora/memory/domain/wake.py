"""Wake admission policy and the claimed input to a reflection pass."""

import hashlib
import json
from bisect import insort
from collections.abc import Iterable, Iterator, Mapping, Sequence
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
from nora.memory.domain.admission_proposals import PassContext
from nora.memory.domain.retrieval import ReadingRoom

WakeReason = Literal["settled", "strong_cue", "batch", "max_age", "clock"]
WakeBrake = (
    Literal["single_flight", "concurrency", "cooldown", "backoff", "empty", "waiting"]
    | SourceBrake
)
#: `access_unread`: rights or membership could not be read, so nothing was tried.
WakeFailure = Literal["error", "cancelled", "timeout", "bound", "room_busy", "access_unread"]
WAKE_CLOCK_KINDS = ("deadline",)
#: A due look at what she already holds: it joins the next wake, or starts one after the sweep.
WAITING_CLOCK_KINDS = ("review_time", "valid_to")
#: The rule of every stimulus no configured source rule names.
DEFAULT_RULE = "default"


#: Why a claim closed without its stimulus being shown: the wake's room or unit may not read it.
OUTSIDE_SCOPE = "outside_reading_scope"


def wake_lane(unit: str) -> str:
    """What a wake of `unit` holds while it runs, so that there is one at a time."""
    return f"wake:{unit}"


@dataclass(frozen=True, slots=True)
class WakeClosed:
    state: Literal["closed"] = "closed"
    observed: tuple[tuple[str, str], ...] = ()
    #: Claimed stimuli the wake could not show: given back and counted, each on its own.
    left_out: tuple[GraphStimulus, ...] = ()
    #: Claimed stimuli this wake's scope may not read: closed with that reason, never retried.
    unreadable: tuple[GraphStimulus, ...] = ()
    #: Some membership could not be read, so what was left out spends no attempt.
    access_unread: bool = False
    #: What it wrote with and read as, for the step that names things after it.
    context: PassContext | None = field(default=None, compare=False)
    room: ReadingRoom | None = field(default=None, compare=False)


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
        if (
            self.emission.disposition(source, platform, event_kind) == "ride_along"
            or self.emission.suppresses(source, platform, event_kind)
        ):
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

    def suppresses(self, stimulus: GraphStimulus) -> bool:
        """Whether the emission policy withholds it now, so no wake starts on it or carries it."""
        return self.emission.suppresses(
            stimulus.policy_source, stimulus.platform, stimulus.event_kind,
        )

    def urgent(self, stimulus: GraphStimulus) -> bool:
        return stimulus.urgent and self.rule_of(stimulus)[1].disposition == "urgent_capable"

    def attempts(self, pending: Iterable[tuple[GraphStimulus, int]]) -> int:
        """Failed attempts that back the unit off: a ride-along's never do."""
        return max((n for s, n in pending if n and not self.rides(s)), default=0)


@dataclass(frozen=True, slots=True)
class RuleTriggers:
    """What one source rule has spent: closed wakes it triggered, read at one instant."""

    last_closed: datetime
    closed: Mapping[date, int]  # by local day in the policy's zone


@dataclass(frozen=True, slots=True)
class WakeHistory:
    unit_in_flight: bool = False
    in_flight: int = 0
    latest_claim: datetime | None = None
    latest_closed_claim: datetime | None = None
    latest_settled: datetime | None = None
    # Keyed by room scope and rule: a direct room spends apart from its unit (None).
    triggers: Mapping[tuple[str | None, str], RuleTriggers] = field(default_factory=dict)
    # Inputs an outage of access gave back, by stimulus key: when, and after how many tries.
    deferred: Mapping[tuple[str, str, str], tuple[datetime, int]] = field(default_factory=dict)

    def ready(self, stimulus: GraphStimulus, policy: WakePolicy) -> datetime:
        """When a wake may take `stimulus`: once due and, after an outage, past its own pause."""
        back = self.deferred.get((stimulus.kind, stimulus.graph_id, stimulus.occurrence))
        if back is None:
            return stimulus.eligible_at
        settled, tries = back
        return max(stimulus.eligible_at,
                   settled + _after(_backoff(policy, tries), strictly=False))


@dataclass(frozen=True, slots=True)
class WakeDecision:
    reason: WakeReason | None = None
    brake: WakeBrake | None = None
    trigger_rule: str = DEFAULT_RULE
    # Every group ready to wake that its own cooldown or cap held back.
    source_brakes: tuple[tuple[str, SourceBrake], ...] = ()


def _backoff(policy: WakePolicy, attempts: int) -> float:
    # A long outage counts on; past 32 doublings the pause is the longest anyway.
    return min(policy.backoff_max_seconds, policy.cooldown_seconds * 2 ** min(attempts - 1, 32))


def _after(seconds: float, *, strictly: bool) -> timedelta:
    """The shortest whole-microsecond wait that reaches, or strictly passes, `seconds`."""
    wait = timedelta(seconds=seconds)
    reached = wait.total_seconds() > seconds if strictly else wait.total_seconds() >= seconds
    return wait if reached else wait + _QUANTUM


_QUANTUM = timedelta(microseconds=1)
#: Why a group qualifies, its precedence (urgent, clock, then the rest) and since when.
_Trigger: TypeAlias = tuple[int, datetime, WakeReason]


class _Group:
    """One source rule's waiting stimuli."""

    def __init__(self, rule: SourceWakeRule, policy: WakePolicy) -> None:
        self.rule = rule
        self._policy = policy
        self._cue_quiet = _after(policy.cue_quiet_seconds, strictly=False)
        self._quiet, self._max_age, self._sweep = (
            _after(default if own is None else own, strictly=True) for own, default in (
                (rule.quiet_seconds, policy.quiet_seconds),
                (rule.max_age_seconds, policy.max_age_seconds),
                (rule.sweep_seconds, policy.sweep_seconds),
            )
        )
        self._batch_min = policy.batch_min if rule.batch_min is None else rule.batch_min
        self._arrivals: list[datetime] = []
        self._cue: datetime | None = None
        self._clock: datetime | None = None

    def add(self, stimulus: GraphStimulus) -> None:
        at = stimulus.eligible_at
        if stimulus.kind in WAITING_CLOCK_KINDS:
            due = at + self._sweep
            self._clock = due if self._clock is None else min(self._clock, due)
            return
        insort(self._arrivals, at)  # one given back joins late, with its own older instant
        # Judged per stimulus: the default rule also groups passive feeds, which are never urgent.
        if (self._cue is None or at < self._cue) and self._policy.urgent(stimulus):
            self._cue = at
        if stimulus.kind in WAKE_CLOCK_KINDS:
            self._clock = at if self._clock is None else min(self._clock, at)

    def triggers(self) -> list[_Trigger]:
        """Each condition the group meets with no new arrival, at the instant it starts to hold."""
        arrivals = self._arrivals
        found: list[_Trigger] = []
        if arrivals:
            gathered = arrivals[0] + self._sweep
            if len(arrivals) >= self._batch_min:
                gathered = min(gathered, arrivals[self._batch_min - 1])
            found = [
                (2, max(gathered, arrivals[-1] + self._quiet), "settled"),
                (2, max(gathered, arrivals[0] + self._max_age), "max_age"),
            ]
        if len(arrivals) >= self._policy.batch_max:
            found.insert(1, (2, arrivals[self._policy.batch_max - 1], "batch"))
        if self._clock is not None:
            found.append((1, self._clock, "clock"))
        if self._cue is not None:
            found.append((0, self._cue + self._cue_quiet, "strong_cue"))
        return found

    def trigger(self, now: datetime) -> _Trigger | None:
        """The group's strongest condition at `now` and the first instant one of its rank held."""
        held = [found for found in self.triggers() if found[1] <= now]
        if not held:
            return None
        rank = min(found[0] for found in held)
        ranked = [found for found in held if found[0] == rank]
        return rank, min(found[1] for found in ranked), ranked[0][2]


def _source_holds(
    rule: SourceWakeRule, spent: RuleTriggers | None, policy: WakePolicy,
) -> tuple[tuple[datetime, SourceBrake], ...]:
    """When each of the rule's own brakes let go, or will: its cooldown, then its daily cap."""
    if spent is None:
        return ()
    holds: list[tuple[datetime, SourceBrake]] = []
    if rule.source_cooldown_seconds:
        cooled = spent.last_closed + timedelta(seconds=rule.source_cooldown_seconds)
        holds.append((cooled, "source_cooldown"))
    if (cap := rule.daily_wake_cap) is not None and (
        capped := [day for day, closed in spent.closed.items() if closed >= cap]
    ):
        midnight = datetime.combine(max(capped) + timedelta(days=1), time(), policy.zone)
        holds.append((midnight.astimezone(UTC), "daily_wake_cap"))
    return tuple(holds)


def _arrived(stimulus: GraphStimulus) -> datetime:
    return stimulus.eligible_at


def decide_wake(
    eligible: Sequence[GraphStimulus], history: WakeHistory, now: datetime,
    policy: WakePolicy, *, attempts: int, room: str | None = None,
) -> WakeDecision:
    """Decide for one room scope: the unit's brakes, then each source group on its own."""
    groups: dict[str, _Group] = {}
    for stimulus in sorted(eligible, key=_arrived):
        key, rule = policy.rule_of(stimulus)
        if rule.disposition != "ride_along":
            if key not in groups:
                groups[key] = _Group(rule, policy)
            groups[key].add(stimulus)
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
    admitted: list[tuple[int, datetime, str, WakeReason]] = []
    held: list[tuple[str, SourceBrake]] = []
    for key, group in sorted(groups.items()):
        if (trigger := group.trigger(now)) is None:
            continue
        holds = _source_holds(group.rule, history.triggers.get((room, key)), policy)
        if brake := next((brake for until, brake in holds if now < until), None):
            held.append((key, brake))
            continue
        rank, since, reason = trigger
        # A group its own brake held could not qualify before the brake let go.
        admitted.append((rank, max((since, *(until for until, _ in holds))), key, reason))
    if not admitted:
        return WakeDecision(brake=held[0][1] if held else "waiting", source_brakes=tuple(held))
    _, _, key, reason = min(admitted)
    return WakeDecision(reason, trigger_rule=key, source_brakes=tuple(held))


def claim_batch(
    eligible: Sequence[GraphStimulus], policy: WakePolicy, trigger_rule: str,
) -> tuple[GraphStimulus, ...]:
    """Take the triggering group first, then the rest, each oldest first; keep arrival order.

    Due looks come last in the triggering group: they are older than what started the wake.
    `eligible` is in arrival order. What the emission policy now withholds is left out.
    """
    eligible = [s for s in eligible if not policy.suppresses(s)]
    keys = [policy.rule_of(s) for s in eligible]
    triggering = [key == trigger_rule and rule.disposition != "ride_along" for key, rule in keys]
    order = sorted(range(len(eligible)), key=lambda i: (
        not triggering[i], eligible[i].kind in WAITING_CLOCK_KINDS,
    ))
    return tuple(eligible[i] for i in sorted(order[:policy.batch_max]))


def _unit_opens(history: WakeHistory, policy: WakePolicy, attempts: int) -> datetime | None:
    """When the unit's own cooldown and failure backoff have both let go."""
    if history.latest_settled is None:
        return None
    wait = timedelta(seconds=policy.cooldown_seconds)
    if attempts:
        wait = max(wait, _after(_backoff(policy, attempts), strictly=False))
    return history.latest_settled + wait


def _admissions(
    pending: Sequence[tuple[GraphStimulus, int]], history: WakeHistory, now: datetime,
    policy: WakePolicy, room: str | None,
) -> Iterator[datetime]:
    """Each instant from `now` at which a group can start to admit a wake, in order."""
    # Between two arrivals a group changes only at its own trigger and release instants, so each
    # arrival is added once and nothing is evaluated while every group is still held.
    rules = {key: rule for key, rule in (policy.rule_of(s) for s, _ in pending)
             if rule.disposition != "ride_along"}
    if not rules:
        return
    released = {
        key: max([now, *(until for until, _ in _source_holds(
            rule, history.triggers.get((room, key)), policy,
        ))]) for key, rule in rules.items()
    }
    pending = sorted(pending, key=lambda waiting: history.ready(waiting[0], policy))
    groups: dict[str, _Group] = {}
    attempts = arrived = 0
    at = max(min(released.values()), _unit_opens(history, policy, 0) or now)
    while True:
        while arrived < len(pending) and history.ready(pending[arrived][0], policy) <= at:
            stimulus, failed = pending[arrived]
            arrived += 1
            key, rule = policy.rule_of(stimulus)
            if rule.disposition == "ride_along":
                continue
            attempts = max(attempts, failed)
            if key not in groups:
                groups[key] = _Group(rule, policy)
            groups[key].add(stimulus)
        following = history.ready(pending[arrived][0], policy) if arrived < len(pending) else None
        opens = _unit_opens(history, policy, attempts) or now
        changes = [
            max(at, opens, released[key], since)
            for key, group in groups.items()
            if following is None or released[key] < following
            for _, since, _ in group.triggers()
        ] if following is None or opens < following else []
        for change in sorted(set(changes)):
            if following is None or change < following:
                yield change
        if following is None:
            return
        at = following


def next_wake(
    pending: Sequence[tuple[GraphStimulus, int]], history: WakeHistory, now: datetime,
    policy: WakePolicy, *, target: str | None, room: str | None = None,
) -> tuple[datetime, str] | None:
    """Find the first admission of a batch, one holding the target when given."""
    if history.unit_in_flight or history.in_flight >= policy.max_concurrent_sessions:
        return None
    pending = sorted(pending, key=lambda waiting: waiting[0].eligible_at)

    def decide(at: datetime) -> tuple[WakeDecision, tuple[GraphStimulus, ...]]:
        batch = tuple((s, n) for s, n in pending if history.ready(s, policy) <= at)
        eligible = tuple(s for s, _ in batch)
        return decide_wake(
            eligible, history, at, policy, attempts=policy.attempts(batch), room=room,
        ), eligible

    for at in _admissions(pending, history, now, policy, room):
        decision, eligible = decide(at)
        if decision.reason is None or (target is not None and not any(
            s.graph_id == target for s in claim_batch(eligible, policy, decision.trigger_rule)
        )):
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
