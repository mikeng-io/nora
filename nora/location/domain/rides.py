"""The one railway ride that fits a silent stretch of a past trip. It is a guess, made from the
positions received around the stretch and a region's lines as a plugin gives them, and is worked
out anew for each answer: it is never stored and never becomes a position, a trip or a memory."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise

from nora.domain.presence import PresenceFix

Point = tuple[float, float]

#: A stretch is silent from here on, in time and between its ends. A phone on the way is heard
#: of about every 45 s.
SILENT_MS = 180_000
APART_M = 1_000.0
#: How far a station may lie from the last position before a ride or the first after it: a walk
#: ends at its entrance, and a road tunnel under the harbour begins further off.
NEAR_M = 300.0
STOP_S = 35.0
CHANGE_S = 240.0
MOST_CHANGES = 2
#: How a silence compares with its ride: part of the ride can be seen, and there is walking and
#: waiting beside it.
SHORTEST, LONGEST, BESIDE_S = 0.6, 1.6, 420.0
#: Whoever goes to a train or comes from one walks, or is heard of on its track. A queue before a
#: road tunnel is as slow as a walk, so all that was heard on that side of the silence must fit.
WALKING_MPS = 2.5
ON_TRACK_M = 60.0


@dataclass(frozen=True, slots=True)
class RailStop:
    """A station of one line. `key` is the same wherever another line stops in it."""

    key: str
    name: Mapping[str, str]
    at: Point


@dataclass(frozen=True, slots=True)
class RailLine:
    """A line in one direction, ridden both ways. `ways` is the track from each stop to the next,
    and `kmh` the usual speed between them. Two services of one line share its name."""

    name: Mapping[str, str]
    colour: str
    kmh: float
    stops: tuple[RailStop, ...]
    ways: tuple[tuple[Point, ...], ...]


@dataclass(frozen=True, slots=True)
class GuessedRide:
    """A part of a guess on one line, from the first of `stops` to the last along `path`."""

    line: RailLine
    stops: tuple[RailStop, ...]
    path: tuple[Point, ...]


@dataclass(frozen=True, slots=True)
class Guess:
    """What the time between two received positions probably was."""

    from_ms: int
    to_ms: int
    rides: tuple[GuessedRide, ...]


@dataclass(frozen=True, slots=True)
class _Leg:
    line: int
    first: int
    last: int


_Route = tuple[_Leg, ...]


def metres(a: Point, b: Point) -> float:
    """Flat over the few kilometres in question."""
    return math.hypot(a[0] - b[0], (a[1] - b[1]) * math.cos(math.radians(a[0]))) * 111_320.0


def off_path(at: Point, path: Sequence[Point]) -> float:
    """How far a point lies from a line, in metres."""
    east = math.cos(math.radians(at[0]))

    def off(a: Point, b: Point) -> float:
        ax, ay = (a[1] - at[1]) * east, a[0] - at[0]
        dx, dy = (b[1] - a[1]) * east, b[0] - a[0]
        u = max(0.0, min(1.0, -(ax * dx + ay * dy) / (dx * dx + dy * dy or 1.0)))
        return math.hypot(ax + u * dx, ay + u * dy) * 111_320.0

    return min((off(a, b) for a, b in pairwise(path)), default=math.inf)


class RideGuesser:
    """Finds the ride in each silent stretch of a trip that has finished."""

    def __init__(self, lines: Iterable[RailLine]) -> None:
        self._lines = tuple(lines)
        self._stops = [(i, j, stop) for i, line in enumerate(self._lines)
                       for j, stop in enumerate(line.stops)]
        self._seconds = [[sum(metres(a, b) for a, b in pairwise(way)) / (line.kmh / 3.6)
                          for way in line.ways] for line in self._lines]
        self._tracks = [tuple(p for way in line.ways for p in way) for line in self._lines]

    def guesses(self, line: Sequence[PresenceFix]) -> tuple[Guess, ...]:
        """One for each silent stretch between two positions that one ride fits, and no other."""
        out = []
        for i, (left, back) in enumerate(pairwise(line)):
            if back.ts - left.ts < SILENT_MS or metres(_at(left), _at(back)) < APART_M:
                continue
            route = self._fitting(_at(left), _at(back), (back.ts - left.ts) / 1000)
            if route is None:
                continue
            first, last = self._tracks[route[0].line], self._tracks[route[-1].line]
            before, after = _went(line[:i + 1], first), _went(line[i + 1:], last)
            # One end may say nothing, but neither may say that they went by road.
            if False not in (before, after) and True in (before, after):
                out.append(Guess(
                    left.ts, back.ts, tuple(self._ride(leg) for leg in route)))
        return tuple(out)

    def _fitting(self, left: Point, back: Point, silence_s: float) -> _Route | None:
        """The quickest route, if one pair of stations fits and no other line is about as quick."""
        begins = [s for s in self._stops if metres(left, s[2].at) <= NEAR_M]
        ends = {s[2].key for s in self._stops if metres(back, s[2].at) <= NEAR_M}
        if not begins or not ends:
            return None
        found: dict[tuple[str, str], list[tuple[float, _Route]]] = {}
        for i, j, stop in begins:
            for route in self._routes(i, j, ends - {stop.key}):
                last = route[-1]
                pair = stop.key, self._lines[last.line].stops[last.last].key
                found.setdefault(pair, []).append((self._time(route), route))
        fitting = []
        for routes in found.values():
            quickest, route = min(routes, key=lambda one: one[0])
            if SHORTEST * quickest <= silence_s <= LONGEST * quickest + BESIDE_S:
                fitting.append(None if any(
                    time < quickest + CHANGE_S and self._names(other) != self._names(route)
                    for time, other in routes) else route)
        return fitting[0] if len(fitting) == 1 else None

    def _routes(self, line: int, stop: int, ends: set[str], before: _Route = ()) -> list[_Route]:
        """Every route from a stop to one of `ends`, on no line twice."""
        out: list[_Route] = []
        ridden = {_name(self._lines[leg.line]) for leg in before}
        passed = {self._lines[leg.line].stops[leg.first].key for leg in before}
        for last, there in enumerate(self._lines[line].stops):
            if last == stop or there.key in passed:
                continue
            route = (*before, _Leg(line, stop, last))
            if there.key in ends:
                out.append(route)
            elif len(before) < MOST_CHANGES:
                for i, j, other in self._stops:
                    name = _name(self._lines[i])
                    if (other.key == there.key and name not in ridden
                            and name != _name(self._lines[line])):
                        out += self._routes(i, j, ends, route)
        return out

    def _time(self, route: _Route) -> float:
        between = sum(
            sum(self._seconds[leg.line][min(leg.first, leg.last):max(leg.first, leg.last)])
            + STOP_S * (abs(leg.last - leg.first) - 1) for leg in route)
        return between + CHANGE_S * (len(route) - 1)

    def _names(self, route: _Route) -> tuple[str, ...]:
        return tuple(_name(self._lines[leg.line]) for leg in route)

    def _ride(self, leg: _Leg) -> GuessedRide:
        line, (a, b) = self._lines[leg.line], sorted((leg.first, leg.last))
        stops = line.stops[a:b + 1]
        path = [line.ways[a][0], *(p for way in line.ways[a:b] for p in way[1:])]
        if leg.first > leg.last:
            stops, path = stops[::-1], path[::-1]
        return GuessedRide(line, stops, tuple(path))


def _name(line: RailLine) -> str:
    return next(iter(line.name.values()))


def _at(fix: PresenceFix) -> Point:
    return fix.lat, fix.lng


def _went(side: Sequence[PresenceFix], track: Sequence[Point]) -> bool | None:
    """Whether they went on foot or on the line's track all the way; None where nothing says."""
    steps = [(a, b) for a, b in pairwise(side) if 0 < b.ts - a.ts < SILENT_MS]
    return all(
        metres(_at(a), _at(b)) / ((b.ts - a.ts) / 1000) <= WALKING_MPS
        or max(off_path(_at(a), track), off_path(_at(b), track)) <= ON_TRACK_M
        for a, b in steps) if steps else None
