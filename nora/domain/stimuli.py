"""Decide when pending stimuli warrant a Cognition session from a supplied unit view and clock.
Preserve trigger priority across readers. The watermark is the newest wake row and only grows;
a restart recomputes everything from the rows, and nothing lives only in memory.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Literal, get_args

from .cues import is_rearming, is_strong
from .ticks import due_tick_of_ms, tick_of_ms, tick_start_ms

#: The stimulus kinds. The evaluator handles all of them generically; each is
#: raised by its own producer (ingest for `message`, the evaluator for `time`,
#: the Rollup for `rollup`).
StimulusKind = Literal[
    "message", "social", "play", "rollup", "time", "self", "observation",
]
STIMULUS_KINDS: tuple[str, ...] = get_args(StimulusKind)


#: Keep trigger priority aligned with metric reasons. Rollups ride another wake without
#: triggering one.
WakeReason = Literal[
    "settled", "strong_cue", "batch", "max_age", "time", "self",
]
WAKE_REASONS: tuple[str, ...] = get_args(WakeReason)

#: Claim passive stimuli on every wake so they can be processed without triggering extra
#: sessions. Daily time floors bound the wait; with time_floors = [] a silent unit has none.
RIDES_ALONG: frozenset[str] = frozenset({"rollup"})

#: Why a unit with pending stimuli did NOT wake this tick.
WakeBrake = Literal["single_flight", "cooldown", "backoff", "concurrency"]
WAKE_BRAKES: tuple[str, ...] = get_args(WakeBrake)

#: How a wake row was produced. Kept as a column because the watermark is
#: read per mode.
WakeMode = Literal["live"]
WAKE_MODES: tuple[str, ...] = get_args(WakeMode)

#: The kinds raised by something a person or a source DID, as opposed to the
#: Rollup's derived changes and the clock's (and Cognition's own) due times.
_OBSERVED: frozenset[str] = frozenset(
    {"message", "social", "play", "observation"})


@dataclass(frozen=True)
class NewStimulus:
    """One stimulus to append. `due_ms` is None for an item that is pending as
    soon as it is recorded; a `time` or `self` stimulus sets it."""

    unit: str
    kind: StimulusKind
    item: str
    ref: str
    at_ms: int
    platform: str | None = None
    conversation_id: str | None = None
    person_id: str | None = None
    cues: tuple[str, ...] = ()
    #: A person's reply to her message within `reply_quiet_seconds`
    #: does not by itself wake Cognition: it waits for the next wake. Recorded
    #: and consumed like any other stimulus; it never trips a trigger.
    waits: bool = False
    due_ms: int | None = None


@dataclass(frozen=True)
class Stimulus:
    """A stimulus as stored. `pending_since_ms` is when it became pending:
    its due time if it has one, else when it was recorded."""

    id: int
    unit: str
    kind: str
    item: str
    ref: str
    at_ms: int
    recorded_at_ms: int
    platform: str | None = None
    conversation_id: str | None = None
    person_id: str | None = None
    cues: tuple[str, ...] = ()
    waits: bool = False
    due_ms: int | None = None

    @property
    def pending_since_ms(self) -> int:
        return self.due_ms if self.due_ms is not None else self.recorded_at_ms

    @property
    def pending_tick(self) -> int:
        """Report the containing tick only. Exact eligibility comes from eligible_ms because a
        tick can start before the stimulus.
        """
        return (
            due_tick_of_ms(self.due_ms) if self.due_ms is not None
            else tick_of_ms(self.recorded_at_ms)
        )

    @property
    def eligible_ms(self) -> int:
        """Round deadlines up to their eligible minute boundary so a wake cannot consume them
        early.
        """
        return (
            tick_start_ms(due_tick_of_ms(self.due_ms))
            if self.due_ms is not None else self.recorded_at_ms
        )


@dataclass(frozen=True)
class WakeRow:
    """A recorded wake. `through_stimulus_id` and
    `at_ms` ARE the unit's watermark once this is its newest row."""

    id: int
    unit: str
    mode: str
    reason: str
    from_stimulus_id: int
    through_stimulus_id: int
    stimulus_count: int
    eligible_count: int
    oldest_pending_ms: int | None
    cut_cooldown: bool
    at_ms: int
    recorded_at_ms: int
    detail: dict[str, object] = field(default_factory=dict)
    #: Written with a session hook wired: the wake awaits an outcome row and
    #: is EXPIRED (read as failed) when it has none past the session timeout.
    tracked: bool = False
    #: Stimuli inside `[.., through_stimulus_id]` this wake did NOT claim, so
    #: they stay pending (`Watermark.unclaimed`). Empty for a wake that claims
    #: everything pending.
    unclaimed_ids: tuple[int, ...] = ()
    #: The stimuli this wake claimed (`stimulus_claim` rows, and the `claimed`
    #: key in its own `detail`): the append-only fact of what it consumed.
    claimed_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class NewWake:
    unit: str
    mode: WakeMode
    reason: WakeReason
    from_stimulus_id: int
    through_stimulus_id: int
    stimulus_count: int
    eligible_count: int
    oldest_pending_ms: int | None
    cut_cooldown: bool
    at_ms: int
    detail: dict[str, object] = field(default_factory=dict)
    tracked: bool = False
    unclaimed_ids: tuple[int, ...] = ()
    #: The stimuli the wake takes — `decide`'s claim. `record_wake` writes
    #: them as `stimulus_claim` rows: the per-row append-only fact the
    #: pending read consumes by (a range could never say "all but these").
    claimed_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class WakeGuard:
    """Revalidate the decision under the unit lock because another wake can change the claim
    range before persistence.
    """

    last_wake_id: int | None
    last_outcome: str | None


#: Strike only proven agenda failures because an outage must never discard a human message.
FAILURE_CAUSES: tuple[str, ...] = ("infra", "agenda")
DEFAULT_FAILURE_CAUSE = "infra"
#: Successful and cancelled sessions carry no failure cause so they cannot inflate
#: infrastructure failures.
NO_CAUSE = "none"
OUTCOME_CAUSES: tuple[str, ...] = (*FAILURE_CAUSES, NO_CAUSE)


#: Classify restart interruptions as cancellation because they say nothing about agenda quality
#: or service health.
RESTART_DETAIL = "restart"


def is_restart_detail(detail: str) -> bool:
    return detail == RESTART_DETAIL or detail.startswith(f"{RESTART_DETAIL}:")


def stored_cause(outcome: str, cause: str) -> str:
    """The cause an outcome row is written with: `none` for `closed` and
    `cancelled`, the classified one otherwise. The ONE rule both stores apply."""
    return NO_CAUSE if outcome in ("closed", "cancelled") else cause


#: Check stop reasons because Strands can return normally after a bound interrupts the loop.
LIMIT_STOP_REASONS: tuple[str, ...] = (
    "limit_turns", "limit_total_tokens", "limit_output_tokens",
)


class AgendaError(Exception):
    """Reserve agenda failure for proven input faults. A context overflow alone cannot establish
    the cause.
    """


def classify_failure(exc: BaseException) -> str:
    """Default SDK exceptions to infrastructure because even apparent context errors may
    originate upstream.
    """
    if isinstance(exc, AgendaError):
        return "agenda"
    return "infra"


_OVERFLOW_NAME = "ContextWindowOverflowException"

#: Words in an error chain that say the provider or the transport failed, not
#: the size of the request: a per-minute token budget, a throttle, an outage, a
#: gateway, a timeout. Any one of them keeps an overflow `infra`.
_TRANSPORT_MARKERS = (
    "per minute", "tokens per min", "tpm", "rate limit", "rate_limit", "too many requests",
    "throttl", "overloaded", "unavailable", "bad gateway", "gateway", "timed out",
    "timeout", "internal server error", "connection", "service", "quota", "capacity",
    "try again",
)

#: The only HTTP status a size fault comes back with. Anything else on the
#: chain (413 «too many tokens per minute», 429, 5xx) is transport.
_SIZE_FAULT_STATUS = 400

#: An HTTP status quoted in a message: only right after «error code», «status»
#: or «http» (so «8192 tokens» or «500 tokens» never matches).
_TEXT_STATUS = re.compile(r"(?:error code|status(?: code)?|http(?: status)?)\W{0,3}([1-5]\d\d)\b")


def is_context_overflow(exc: BaseException) -> bool:
    """The exception is (a subclass of) Strands' `ContextWindowOverflowException`,
    matched by name because `nora.domain` may not import the SDK."""
    return any(c.__name__ == _OVERFLOW_NAME for c in type(exc).__mro__)


def _chain(exc: BaseException) -> list[BaseException]:
    seen: list[BaseException] = []
    todo: list[BaseException | None] = [exc]
    while todo and len(seen) < 12:
        e = todo.pop()
        if e is None or any(e is x for x in seen):
            continue
        seen.append(e)
        todo.extend((e.__cause__, e.__context__))
    return seen


def transport_evidence(exc: BaseException) -> bool:
    """Favor retaining input when a provider or network failure appears anywhere in the
    exception chain: a false positive keeps a message, a false negative retracts one.
    """
    for e in _chain(exc):
        for attr in ("status_code", "status", "http_status"):
            code = getattr(e, attr, None)
            if isinstance(code, int) and not isinstance(code, bool) and code != _SIZE_FAULT_STATUS:
                return True
        response = getattr(e, "response", None)
        response_code = getattr(response, "status_code", None)
        if response_code is None and isinstance(response, dict):
            # botocore's ClientError: the status is in the response metadata.
            meta = response.get("ResponseMetadata")
            response_code = meta.get("HTTPStatusCode") if isinstance(meta, dict) else None
        if (
            isinstance(response_code, int)
            and not isinstance(response_code, bool)
            and response_code != _SIZE_FAULT_STATUS
        ):
            return True
        if isinstance(e, TimeoutError | ConnectionError | OSError):
            return True
        text = str(e).lower()
        if any(m in text for m in _TRANSPORT_MARKERS):
            return True
        # A status a wrapper flattened into the message ("Error code: 500 - ...").
        # Only after a status-style prefix, so a token count never matches.
        if any(int(m) != _SIZE_FAULT_STATUS for m in _TEXT_STATUS.findall(text)):
            return True
    return False


def prove_overflow_is_the_agenda(
    exc: BaseException, *, estimated_tokens: int, window_tokens: int | None,
    window_fraction: float, previously_overflowed: bool,
) -> bool:
    """Require repeated overflow on this agenda or a subset, a known window near capacity and no
    provider failure. None for window size proves nothing.
    """
    return (
        is_context_overflow(exc)
        and not transport_evidence(exc)
        and window_tokens is not None
        and window_tokens > 0
        and estimated_tokens >= window_fraction * window_tokens
        and previously_overflowed
    )


#: How a tracked wake ended (`cognition_wake_outcome`). Only `closed` advances
#: the watermark; the other three return the wake's stimuli to pending.
WAKE_OUTCOMES: tuple[str, ...] = ("closed", "failed", "timeout", "cancelled")


@dataclass(frozen=True)
class Watermark:
    """Bound reads by the latest nonfailed wake. Zero marks a unit that has never woken."""

    through_stimulus_id: int = 0
    through_ms: int = 0
    unclaimed: frozenset[int] = frozenset()
    claimed: frozenset[int] = frozenset()

    @classmethod
    def of(cls, wake: WakeRow | None) -> Watermark:
        if wake is None:
            return cls()
        return cls(
            wake.through_stimulus_id, wake.at_ms,
            frozenset(wake.unclaimed_ids), frozenset(wake.claimed_ids),
        )


@dataclass(frozen=True)
class WakePolicy:
    """The wake policy's numbers. Every value is a starting guess.

    `session_seconds` is how long a wake with no session
    hook (a test's evaluator) is treated as running."""

    quiet_seconds: float = 1800.0  # ([cognition])
    cue_quiet_seconds: float = 120.0
    batch_max: int = 80
    max_age_seconds: float = 3600.0
    cooldown_seconds: float = 300.0
    max_concurrent_sessions: int = 2
    session_seconds: float = 60.0
    #: How long a TRACKED wake may stay OPEN (no outcome row) before it is
    #: EXPIRED, read as failed: it stops holding its unit and its stimuli
    #: return. A session's own wall clock ends a margin before it.
    session_timeout_seconds: float = 900.0
    #: Back off repeated failures per unit because retrying at ordinary cooldown can sustain an
    #: outage. Closure resets the streak.
    backoff_max_seconds: float = 21600.0
    #: After this many consecutive failures the stimuli the failing wakes
    #: claimed are parked (retracted, reason `failed`): an always-failing agenda
    #: stops instead of retrying the same input for ever.
    max_consecutive_failures: int = 5


SessionState = Literal["running", "closed", "failed"]


@dataclass(frozen=True)
class LastSession:
    """Time out from the wake's own timestamp even without a session row. A missing outcome can
    mean expiry. A missing state means the wake was untracked.
    """

    state: SessionState
    started_at_ms: int
    ended_at_ms: int | None = None
    outcome: str | None = None
    #: Why a `failed` state failed (`FAILURE_CAUSES`). An EXPIRED wake (no
    #: outcome row: a kill, a crash) is `infra`.
    cause: str = DEFAULT_FAILURE_CAUSE


def wake_state(
    *, tracked: bool, recorded_at_ms: int, outcome: str | None,
    outcome_at_ms: int | None, stale_before_ms: int | None, cause: str | None = None,
) -> LastSession | None:
    """Derive one wake state across stores. A None timeout cutoff disables tracking and leaves
    an outcome-free wake as a watermark.
    """
    if outcome is not None:
        return LastSession(
            state="closed" if outcome == "closed" else "failed",
            started_at_ms=recorded_at_ms, ended_at_ms=outcome_at_ms, outcome=outcome,
            # Normalised on READ: an older outcome row carries
            # `infra` for a closed or cancelled wake, and the append-only table
            # is never rewritten to say otherwise.
            cause=stored_cause(outcome, cause or DEFAULT_FAILURE_CAUSE),
        )
    if not tracked or stale_before_ms is None:
        return None
    if recorded_at_ms < stale_before_ms:
        return LastSession(state="failed", started_at_ms=recorded_at_ms)
    return LastSession(state="running", started_at_ms=recorded_at_ms)


@dataclass(frozen=True)
class UnitView:
    """Unit snapshot for a single decision, including pending work and strikes on items returned
    to the next agenda.
    """

    unit: str
    pending: tuple[Stimulus, ...]
    last_activity_ms: int | None
    last_wake: WakeRow | None
    # None: derive the watermark from last_wake.
    mark: Watermark | None = None
    last_session: LastSession | None = None
    tracked: bool = False
    live: bool = False
    carry: Mapping[int, int] = field(default_factory=dict)
    #: The unit's consecutive failed or timed-out wakes, newest first, ended by
    #: a `closed` one (`failure_streak`); a `cancelled` or still-open wake
    #: neither counts nor ends it. 0 for an untracked reader.
    failures: int = 0
    #: Only proven agenda failures contribute strikes because outages cannot establish bad
    #: input.
    agenda_failures: int = 0
    #: Keep the failed claim range with its watermark so later arrivals cannot inherit strikes
    #: for unseen work.
    failed_mark: Watermark | None = None
    #: Leave unsupported kinds pending and unclaimed because a session without the skill cannot
    #: consume them.
    inert_kinds: frozenset[str] = frozenset()

    @property
    def watermark(self) -> Watermark:
        return self.mark if self.mark is not None else Watermark.of(self.last_wake)


@dataclass(frozen=True)
class Verdict:
    """`reason` set: wake now, consuming `pending` up to `through_stimulus_id`.
    `reason` None and `brake` set: a trigger held but a brake stopped it.
    Both None: nothing holds."""

    reason: WakeReason | None = None
    brake: WakeBrake | None = None
    cut_cooldown: bool = False
    through_stimulus_id: int = 0
    stimulus_count: int = 0
    eligible_count: int = 0
    oldest_pending_ms: int | None = None
    #: The stimuli the wake takes (`claim`), and the ones inside its range it
    #: leaves pending.
    claimed_ids: frozenset[int] = frozenset()
    unclaimed_ids: tuple[int, ...] = ()


def failure_streak(newest_first: Iterable[LastSession | None]) -> int:
    """Count failures newest first. Skip open or cancelled wakes and stop at closed or untracked
    ones.
    """
    n = 0
    for state in newest_first:
        if state is None or state.state == "closed":
            break
        if state.state == "running" or state.outcome == "cancelled":
            continue
        n += 1
    return n


def agenda_failure_streak(newest_first: Iterable[LastSession | None]) -> int:
    """Skip infrastructure failures when counting agenda strikes because outages neither prove
    nor clear a bad agenda.
    """
    n = 0
    for state in newest_first:
        if state is None or state.state == "closed":
            break
        if state.state == "running" or state.outcome == "cancelled" or state.cause != "agenda":
            continue
        n += 1
    return n


def failure_run(
    newest_first: Iterable[tuple[WakeRow, LastSession | None]],
) -> tuple[int, int, Watermark | None]:
    """Derive both failure streaks and the failed watermark together from the same newest-first
    snapshot.
    """
    pairs = list(newest_first)
    n = failure_streak(state for _, state in pairs)
    agenda = agenda_failure_streak(state for _, state in pairs)
    if agenda == 0:
        return n, 0, None
    mark: Watermark | None = None
    claimed: set[int] = set()
    for wake, state in pairs:
        if state is None or state.state == "closed":
            break
        if state.state == "failed" and state.cause == "agenda" and state.outcome != "cancelled":
            # The run's newest agenda-failed wake names the mark; the strike's
            # claimed set is EVERY agenda-failed wake's claims in it.
            if mark is None:
                mark = Watermark.of(wake)
            claimed.update(wake.claimed_ids)
    if mark is None:
        return n, agenda, None
    return n, agenda, replace(mark, claimed=frozenset(claimed))


def backoff_ms(failures: int, policy: WakePolicy) -> int:
    """How long after a wake ended the unit's next wake waits: the cooldown,
    doubled for each failure past the first, capped."""
    cooldown = int(policy.cooldown_seconds * 1000)
    if failures <= 1:
        return cooldown
    cap = int(policy.backoff_max_seconds * 1000)
    return int(max(cooldown, min(cap, cooldown * 2 ** min(failures - 1, 40))))


def in_flight(last_wake: WakeRow | None, policy: WakePolicy, now_ms: int) -> bool:
    """Whether the unit's last (would-)session is still running at `now_ms`,
    by the SHADOW assumption (`session_seconds`). Only meaningful with no
    session hook; `unit_in_flight` is the one the evaluator asks."""
    return (
        last_wake is not None
        and now_ms < last_wake.at_ms + int(policy.session_seconds * 1000)
    )


def unit_in_flight(view: UnitView, policy: WakePolicy, now_ms: int) -> bool:
    """Suppress overlapping sessions while the recorded wake is open or its task remains alive
    locally.
    """
    if not view.tracked:
        return in_flight(view.last_wake, policy, now_ms)
    if view.live:
        return True
    # Trust the view's timeout decision because recomputing at a boundary can disagree with its
    # watermark.
    session = view.last_session
    return session is not None and session.state == "running"


def _cool_base(view: UnitView, policy: WakePolicy) -> int | None:
    """When the unit's last (would-)session ended, or is presumed to have."""
    wake = view.last_wake
    if wake is None:
        return None
    if not view.tracked:
        return wake.at_ms + int(policy.session_seconds * 1000)
    session = view.last_session
    if session is None:
        return wake.at_ms
    if session.ended_at_ms is not None:
        return session.ended_at_ms
    return session.started_at_ms + int(policy.session_timeout_seconds * 1000)


def _cooling(view: UnitView, policy: WakePolicy, now_ms: int) -> bool:
    """The plain cooldown after the last session."""
    base = _cool_base(view, policy)
    return base is not None and now_ms < base + int(policy.cooldown_seconds * 1000)


def _backing_off(view: UnitView, policy: WakePolicy, now_ms: int) -> bool:
    """The extra wait a failing unit owes past the cooldown (`backoff_ms`)."""
    if view.failures <= 1:
        return False
    base = _cool_base(view, policy)
    return base is not None and now_ms < base + backoff_ms(view.failures, policy)


def _strong_pending(view: UnitView, stimuli: list[Stimulus]) -> bool:
    """Restrict immediate repeats to rearming cues using the last nonfailed wake across restarts."""
    last = view.last_wake
    session = view.last_session
    # A strong-cue wake whose session FAILED, timed out or was cancelled (a
    # restart included) put its stimuli back: that datetime was never read, so
    # it still re-arms. Only a session that ran (`closed`, or untracked) did.
    read = session is None or session.state != "failed"
    if last is not None and last.reason == "strong_cue" and read:
        return any(is_rearming(s.cues) for s in stimuli)
    return any(is_strong(s.cues) for s in stimuli)


def _trigger(view: UnitView, policy: WakePolicy, now_ms: int) -> WakeReason | None:
    """Waiting replies reset quiet but cannot trigger a wake. Take the first eligible trigger."""
    eligible = [s for s in view.pending if can_wake(s, view)]
    if not eligible:
        return None
    quiet_ms = (
        None if view.last_activity_ms is None else now_ms - view.last_activity_ms
    )

    def quiet_for(seconds: float) -> bool:
        return quiet_ms is None or quiet_ms >= seconds * 1000

    # Require human activity for room quiet because scheduled floors otherwise look like settled
    # conversations.
    observed = [s for s in eligible if s.kind in _OBSERVED]
    if observed and quiet_for(policy.quiet_seconds):
        return "settled"
    if _strong_pending(view, observed) and quiet_for(policy.cue_quiet_seconds):
        return "strong_cue"
    if len(eligible) >= policy.batch_max:
        return "batch"
    oldest = min(s.pending_since_ms for s in eligible)
    if now_ms - oldest >= policy.max_age_seconds * 1000:
        return "max_age"
    if any(s.kind == "time" for s in eligible):
        return "time"
    if any(s.kind == "self" for s in eligible):
        return "self"
    return None


def decide(view: UnitView, policy: WakePolicy, now_ms: int) -> Verdict:
    """Apply cooldown before trigger selection so consecutive strong cues cannot bypass it.
    Restrict repeated strong wakes until rearmed.
    """
    reason = _trigger(view, policy, now_ms)
    if reason is None:
        return Verdict()
    if unit_in_flight(view, policy, now_ms):
        return Verdict(brake="single_flight")
    cut = False
    cooling = _cooling(view, policy, now_ms)
    if cooling or _backing_off(view, policy, now_ms):
        strong = _strong_pending(view, [s for s in view.pending if can_wake(s, view)])
        last_cut = view.last_wake is not None and view.last_wake.cut_cooldown
        quiet_ms = (
            None if view.last_activity_ms is None else now_ms - view.last_activity_ms
        )
        cue_quiet = quiet_ms is None or quiet_ms >= policy.cue_quiet_seconds * 1000
        # A strong cue cuts a cooldown ONCE, and never a backoff: a unit whose
        # sessions keep failing must not be woken every `cue_quiet_seconds` by
        # a room that keeps saying a time.
        if not (cooling and view.failures == 0 and strong and cue_quiet and not last_cut):
            return Verdict(brake="cooldown" if cooling else "backoff")
        reason, cut = "strong_cue", True
    claimed = claim(view, reason)
    eligible = [s for s in claimed if can_wake(s, view)]
    through = max(view.watermark.through_stimulus_id, max(s.id for s in claimed))
    taken = {s.id for s in claimed}
    return Verdict(
        reason=reason,
        cut_cooldown=cut,
        # Never lower the watermark because claiming an older timed item would reopen
        # intervening work.
        through_stimulus_id=through,
        stimulus_count=len(claimed),
        eligible_count=len(eligible),
        oldest_pending_ms=min(s.pending_since_ms for s in eligible),
        claimed_ids=frozenset(taken),
        # Name only visible unclaimed items for early reconsideration because unseen items
        # remain pending without a claim.
        unclaimed_ids=tuple(sorted(
            {s.id for s in view.pending if s.id not in taken and s.id <= through}
        )),
    )


#: Time and self wakes claim only their own kind and passive companions.
_OWN_KIND_REASONS: frozenset[str] = frozenset({"time", "self"})


def can_wake(stimulus: Stimulus, view: UnitView) -> bool:
    """Exclude waiting replies, disabled kinds and passive items so age metrics track only work
    capable of triggering a wake.
    """
    return (
        not stimulus.waits
        and stimulus.kind not in view.inert_kinds
        and stimulus.kind not in RIDES_ALONG
    )


def claim(view: UnitView, reason: WakeReason) -> list[Stimulus]:
    """Claim all pending work for room-wide triggers. Targeted wakes take their kind plus
    passive items so unrelated work remains pending.
    """
    live = [s for s in view.pending if s.kind not in view.inert_kinds]
    if reason in _OWN_KIND_REASONS:
        return [
            s for s in live
            if (s.kind == reason and not s.waits) or s.kind in RIDES_ALONG
        ]
    return live
