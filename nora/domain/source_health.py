"""Typed source-health state: what restarts the collector, and what a reading says of one of
Nora's own parts (docs/design/web/status.md)."""

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal

#: The scope of a reading taken for the status read alone. An empty scope tells memory that a
#: source was watched, so what is written there decides what it takes for covered.
STATUS_SCOPE = "status"

PartState = Literal["ok", "degraded", "unavailable", "unknown"]
FaultReason = Literal[
    "signed_out", "reconnecting", "not_answering", "behind", "refused", "no_model", "not_asked"]
#: The reasons that are about Nora alone and no person, so everyone signed in is told them.
TOLD_TO_EVERYONE: frozenset[FaultReason] = frozenset({"no_model", "not_asked"})

#: What each recorded outcome says of its part. One that is not here says nothing: unknown.
OUTCOME_STATES: Mapping[str, PartState] = MappingProxyType({
    # A bridge. A quiet one (`stale`) is well: nobody wrote.
    "up": "ok", "stale": "ok", "degraded": "degraded", "down": "unavailable",
    "signed_out": "unavailable",
    # A location circle; `unavailable` is any source's own word for a read that failed.
    "ok": "ok", "unavailable": "unavailable", "empty_circle": "unavailable",
    "challenge": "unavailable", "banned": "unavailable",
    # An activity source that turned Nora herself away.
    "refused": "unavailable",
    # Her model: none is chosen, or no call has shown how it is since she started, no fault.
    "no_model": "unavailable", "not_asked": "unknown",
})
#: The outcomes that also say why. No other recorded outcome tells one reason from another.
OUTCOME_REASONS: Mapping[str, FaultReason] = MappingProxyType(
    {"banned": "refused", "refused": "refused", "signed_out": "signed_out",
     "no_model": "no_model", "not_asked": "not_asked"})


@dataclass(frozen=True, slots=True)
class HealthTransition:
    """The collector's persisted lifecycle state."""

    scope: str
    outcome: str
    at_ms: int
    marker: Literal["session", "clean_probe"] | None = None
    backoff_seconds: int | None = None


@dataclass(frozen=True, slots=True)
class HealthTrack:
    """One thing a part's state is made of: a recorded source, and its scope where it has several.
    Never a person's account."""

    source: str
    scope: str = ""


@dataclass(frozen=True, slots=True)
class RecordedPart:
    """A part of Nora that is switched on, and how its record is read. After a good reading,
    silence longer than `silence_ms` is unknown; the last fault stands for `stands_ms`.
    `everyone` is what a person who may not manage is shown of it."""

    id: str
    tracks: tuple[HealthTrack, ...]
    silence_ms: int
    stands_ms: int
    everyone: Literal["nothing", "state", "state_and_since"] = "nothing"
    #: Lives on an account: while nobody has ever given it one it is no part of Status.
    needs_account: bool = False


@dataclass(frozen=True, slots=True)
class PartNow:
    """A part's state now, and since when it is recorded. `since_ms` is None while the part is
    well, and when its state began before the time that was looked back over."""

    state: PartState = "unknown"
    reason: FaultReason | None = None
    since_ms: int | None = None
    recorded_since_ms: int | None = None
    #: Nobody has ever given it its account.
    absent: bool = False


@dataclass(frozen=True, slots=True)
class Stretch:
    """A stretch in which a part was not well, or not known; one still going has no end."""

    state: PartState
    reason: FaultReason | None
    from_ms: int
    until_ms: int | None


@dataclass(frozen=True, slots=True)
class PartPast:
    """The newest stretches first, and the time they speak for."""

    stretches: tuple[Stretch, ...]
    since_ms: int
    until_ms: int
    absent: bool = False
