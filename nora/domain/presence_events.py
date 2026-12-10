"""Presence events: the boundaries of stays and trips, observed as items.

A presence event is emitted once per boundary of a computed stay or trip
(docs/design/presence/README.md «Episodes»). It is keyed by its person, its
kind and the start of the episode it bounds, so a recompute of the same
episode emits nothing new.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal, get_args

from nora.domain.mobility import Stay, Trip
from nora.domain.rollup import HealthRow, polls_healthy

PresenceEventKind = Literal["stay_began", "stay_ended", "trip_began", "trip_ended"]
PRESENCE_EVENT_KINDS: tuple[str, ...] = get_args(PresenceEventKind)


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


def source_healthy(
    rows: Sequence[HealthRow], *, circle: str, at_ts: int, observed_ms: int, gap_ms: int,
) -> bool:
    """The circle's collector polled successfully, with no gap over `gap_ms`,
    from the event until `gap_ms` after it (or until the fold's clock, if
    sooner). A stale or failing source proves no arrival or departure."""
    end = min(at_ts + gap_ms, observed_ms)
    return end > at_ts and polls_healthy(
        rows, scope=circle, start_ms=at_ts, end_ms=end, max_gap_ms=gap_ms,
        require_preceding=True,
    )
