"""How often a guessed ride is right, asked of trips whose positions are known: hide those in the
middle, guess, and compare."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from itertools import pairwise
from statistics import median

from nora.domain.presence import PresenceFix
from nora.location.domain.rides import (
    NEAR_M,
    ON_TRACK_M,
    SILENT_MS,
    RailLine,
    RideGuesser,
    metres,
    off_path,
)

#: How near the drawn ride must pass to what was received.
CLOSE_M = 300.0


def _spot(fix: PresenceFix) -> tuple[float, float]:
    return fix.lat, fix.lng


def _closest(trip: Sequence[PresenceFix], stations: Sequence[tuple[float, float]]) -> int:
    """Where a trip came closest to the first station that it came near, or its last position."""
    for fix in trip:
        station = min(stations, key=lambda at: metres(_spot(fix), at))
        if metres(_spot(fix), station) <= NEAR_M:
            return min(range(len(trip)), key=lambda i: metres(_spot(trip[i]), station))
    return len(trip) - 1


def check_guesses(
    trips: Iterable[tuple[Sequence[PresenceFix], bool]], lines: Sequence[RailLine],
) -> Counter[str]:
    """Over trips with whether the phone said that they drove, counts by what each trip was."""
    guesser, out = RideGuesser(lines), Counter[str]()
    stations = [stop.at for line in lines for stop in line.stops]
    tracks = [[p for way in line.ways for p in way] for line in lines]
    for trip, driving in trips:
        if any(b.ts - a.ts >= SILENT_MS for a, b in pairwise(trip)):
            continue
        first, last = _closest(trip, stations), len(trip) - 1 - _closest(trip[::-1], stations)
        hidden = [_spot(fix) for fix in trip[first + 1:last]]
        if len(hidden) < 3:
            continue
        along = max(sum(off_path(p, track) <= ON_TRACK_M for p in hidden) / len(hidden)
                    for track in tracks)
        kind = "rail" if along >= 0.9 else "road" if driving and along < 0.5 else None
        if kind is None:
            continue
        out[kind] += 1
        for guess in guesser.guesses([*trip[:first + 1], *trip[last:]]):
            out[f"{kind}, guessed"] += 1
            path = [p for ride in guess.rides for p in ride.path]
            out[f"{kind}, passes within {CLOSE_M:.0f} m"] += median(
                off_path(p, path) for p in hidden) <= CLOSE_M
    return out
