"""Presence events: the boundaries of stays and trips, observed as items.

A presence event is emitted once per boundary of a computed stay or trip
(docs/design/presence/README.md «Episodes»). It is keyed by its person, its
kind and the start of the episode it bounds, so a recompute of the same
episode emits nothing new.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal, get_args

from nora.domain.mobility import CHUNK_GAP_MS, DWELL_CAP_MS, Stay, Trip
from nora.domain.rollup import HealthRow, polls_healthy

PresenceEventKind = Literal["stay_began", "stay_ended", "trip_began", "trip_ended"]
PRESENCE_EVENT_KINDS: tuple[str, ...] = get_args(PresenceEventKind)
#: The fixes the fold admits, and so the only fixes that can open or close an episode.
ADMITTED_FIX_ACCURACY_M = 100.0
ADMITTED_FIX_WIRE_STATE = "live"


@dataclass(frozen=True, slots=True)
class PresenceEvent:
    subject_id: str
    person_id: str
    circle_id: str
    kind: PresenceEventKind
    #: The start of the stay or trip this event bounds: the episode's key.
    episode_ts: int
    #: The event's source time: the episode's start or end.
    at_ts: int


def episode_events(
    stays: Iterable[Stay], trips: Iterable[Trip], open_stay: Stay | None,
) -> tuple[PresenceEvent, ...]:
    """Every boundary the fold has observed: both ends of each closed stay and
    trip, and the start of the stay in progress."""
    events: list[PresenceEvent] = []
    for stay in stays:
        events.append(_event(stay, "stay_began", stay.started_ts))
        events.append(_event(stay, "stay_ended", stay.ended_ts))
    for trip in trips:
        events.append(_event(trip, "trip_began", trip.started_ts))
        events.append(_event(trip, "trip_ended", trip.ended_ts))
    if open_stay is not None:
        events.append(_event(open_stay, "stay_began", open_stay.started_ts))
    return tuple(dict.fromkeys(sorted(events, key=lambda e: (e.at_ts, e.kind))))


def _event(episode: Stay | Trip, kind: PresenceEventKind, at_ts: int) -> PresenceEvent:
    return PresenceEvent(
        episode.subject_id, episode.person_id, episode.circle_id, kind,
        episode.started_ts, at_ts,
    )


#: Member states the collector can locate a person in; every other state proves nothing.
LOCATABLE = frozenset({"live", "stale"})


@dataclass(frozen=True, slots=True)
class MemberState:
    state: str
    at_ms: int


def proof_interval(
    kind: PresenceEventKind, at_ts: int, *, previous_fix: int | None, next_fix: int | None,
) -> tuple[int, int]:
    """What must have been observed for the boundary to be true: from the last fix
    before an arrival, or from a departure until the next fix."""
    if kind.endswith("_began"):
        return previous_fix or at_ts - DWELL_CAP_MS, at_ts
    return at_ts, next_fix or at_ts + DWELL_CAP_MS


def is_news(event: PresenceEvent, *, observed_ms: int) -> bool:
    """A boundary first seen over `CHUNK_GAP_MS` after it is recorded and changes nothing now."""
    return observed_ms - event.at_ts <= CHUNK_GAP_MS


def coverage_healthy(
    polls: Sequence[HealthRow], states: Sequence[MemberState], *, circle: str,
    interval: tuple[int, int], observed_ms: int, gap_ms: int,
) -> bool:
    """The circle polled successfully with no gap over `gap_ms` across the whole
    interval, and the person was locatable at its start and throughout it. An interval over
    `CHUNK_GAP_MS` proves nothing: the fold parted there for want of any fix."""
    low, high = interval
    if high > observed_ms or not 0 < high - low <= CHUNK_GAP_MS or not polls_healthy(
        polls, scope=circle, start_ms=low, end_ms=high, max_gap_ms=gap_ms,
        require_preceding=True,
    ):
        return False
    ordered = sorted(states, key=lambda s: s.at_ms)
    before = [s for s in ordered if s.at_ms <= low]
    return bool(before) and before[-1].state in LOCATABLE and all(
        s.state in LOCATABLE for s in ordered if low < s.at_ms <= high
    )
