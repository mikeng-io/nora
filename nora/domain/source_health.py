"""Typed source-health state: what restarts the collector, and what a reading says of one of
Nora's own parts (docs/design/web/status.md)."""

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal

PartState = Literal["ok", "degraded", "unavailable", "unknown"]
FaultReason = Literal["signed_out", "reconnecting", "not_answering", "behind", "refused"]

#: What each recorded outcome says of its part. One that is not here says nothing: unknown.
OUTCOME_STATES: Mapping[str, PartState] = MappingProxyType({
    # A bridge. A quiet one (`stale`) is well: nobody wrote.
    "up": "ok", "stale": "ok", "degraded": "degraded", "down": "unavailable",
    # A location circle; `unavailable` is any source's own word for a read that failed.
    "ok": "ok", "unavailable": "unavailable", "empty_circle": "unavailable",
    "challenge": "unavailable", "banned": "unavailable",
    # An activity account that hides itself was read.
    "private_hidden": "ok",
    # A social login; a stale query leaves one kind of read broken.
    "halted": "unavailable", "locked": "unavailable",
    "backed_off": "degraded", "stale_query": "degraded",
})
#: The outcomes that also say why. No other recorded outcome tells one reason from another.
OUTCOME_REASONS: Mapping[str, FaultReason] = MappingProxyType({"banned": "refused"})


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
    """One thing a part's state is made of: a recorded source and its scope, or with None every
    scope of the source together."""

    source: str
    scope: str | None = ""


@dataclass(frozen=True, slots=True)
class RecordedPart:
    """A part of Nora that is switched on, and how its record is read. After a good reading,
    silence longer than `silence_ms` is unknown; the last fault stands for `stands_ms`."""

    id: str
    tracks: tuple[HealthTrack, ...]
    silence_ms: int
    stands_ms: int
    #: The scopes are people's accounts, read in one round with one time. The round answered if any
    #: account did, and failed if none of several did: one account alone is never the source.
    pooled: bool = False


@dataclass(frozen=True, slots=True)
class PartNow:
    """A part's state now, since when if it is not well, and since when it is recorded."""

    state: PartState = "unknown"
    reason: FaultReason | None = None
    since_ms: int | None = None
    recorded_since_ms: int | None = None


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
