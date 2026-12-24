"""The MTR's lines as the plugin gives them, and how the ride guessed from them does on generated
trips whose positions in the middle are hidden."""

from __future__ import annotations

import math
import random
from itertools import pairwise

import pytest
from nora_hk.plugin import PLUGIN
from nora_hk.transit.rail import rail_lines

from nora.domain.presence import PresenceFix, WireState
from nora.location import check_guesses
from nora.location.domain.rides import SILENT_MS, RideGuesser, metres, off_path

LINES = rail_lines()
BEAT_S = 45


def _trip(moves, pick, noise=15.0):
    """Positions every 45 s along `moves`, each a spot and the seconds taken to get there."""
    at, out, due = 0.0, [], 0.0
    for (a, _), (b, took) in pairwise(moves):
        while due <= at + took:
            u = (due - at) / took if took else 1.0
            lat, lng = (a[i] + (b[i] - a[i]) * u + pick.gauss(0, noise) / 111_320 for i in (0, 1))
            out.append(PresenceFix(
                circle_id="c", person_id="p", ts=int(due * 1000), lat=lat, lng=lng,
                accuracy_m=10.0, wire_state=WireState.LIVE, recorded_at=int(due * 1000)))
            due += BEAT_S
        at += took
    return out


def _near(spot, pick, far=350):
    return tuple(x + pick.uniform(-far, far) / 1.5 / 111_320 for x in spot)


def _drive(pick):
    """A car between the surroundings of two stations: a crooked road, traffic and lights."""
    stops = [stop for line in LINES for stop in line.stops]
    while metres((a := pick.choice(stops)).at, (b := pick.choice(stops)).at) < 2_000:
        pass
    ends = [_near(a.at, pick), _near(b.at, pick)]
    far = metres(*ends)
    bend = [pick.uniform(-0.2, 0.2) * far / 111_320 for _ in range(2)]
    spots = [_near(ends[0], pick, 2_500), ends[0]]
    spots += [tuple(ends[0][i] + (ends[1][i] - ends[0][i]) * n / 12
                    + bend[i] * (1 - abs(n / 6 - 1)) for i in (0, 1)) for n in range(1, 12)]
    spots += [ends[1], _near(ends[1], pick, 2_500)]
    moves, pace = [(spots[0], 0.0)], pick.uniform(25, 60) / 3.6
    for one, other in pairwise(spots):
        moves.append((other, metres(one, other) / (pace * pick.uniform(0.5, 1.3))))
        if pick.random() < 0.4:
            moves.append((other, pick.uniform(10, 60)))
    return _trip(moves, pick)


def _ride(pick):
    """On foot to a train, along its track with a stop at every station, and on foot from it."""
    line = pick.choice(LINES)
    a, b = sorted(pick.sample(range(len(line.stops)), 2))
    path = [(p, i == len(way) - 1) for way in line.ways[a:b] for i, p in enumerate(way)]
    pace = line.kmh / 3.6 * pick.uniform(0.85, 1.15)
    begin, end = line.stops[a].at, line.stops[b].at
    moves = [(_near(begin, pick), 0.0)]
    moves += [(begin, metres(moves[0][0], begin) / 1.2), (begin, pick.uniform(30, 240))]
    for spot, stop in path:
        moves.append((spot, metres(moves[-1][0], spot) / pace))
        if stop:
            moves.append((spot, 35.0))
    out = _near(end, pick)
    return _trip([*moves, (out, metres(end, out) / 1.2)], pick), line, (a, b)


def test_every_line_runs_through_its_stations_and_names_them():
    assert PLUGIN.rail_lines is not None and PLUGIN.rail_lines() == LINES
    assert len({line.name["en"] for line in LINES}) == 10
    for line in LINES:
        assert set(line.name) == {"en", "zh-Hant", "zh-Hans"} and len(line.colour) == 7
        for stop, way in zip(line.stops, line.ways, strict=False):
            assert way[0] == stop.at and set(stop.name) == {"en", "zh-Hant", "zh-Hans"}
        assert all(a[-1] == b[0] for a, b in pairwise(line.ways))


def test_a_car_between_two_stations_hardly_ever_gets_a_ride():
    pick = random.Random(152)
    found = check_guesses([(_drive(pick), True) for _ in range(300)], LINES)
    assert found["road"] >= 200
    assert found["road, guessed"] <= found["road"] / 20, found


#: The two ends of each road tunnel under the harbour, in metres north and east of a station.
TUNNELS = {
    "Cross-Harbour": (("銅鑼灣", 480, -90), ("紅磡", -330, -190)),
    "Eastern": (("太古", 510, -420), ("油塘", 180, -640)),
    "Western": (("西營盤", 420, 160), ("柯士甸", -350, -1030)),
}


def _off(spot, north, east):
    return spot[0] + north / 111_320, spot[1] + east / 111_320 / math.cos(math.radians(spot[0]))


def _road(pick, spot, way, far, track=None):
    """A road of `far` metres from `spot`, off towards `way`, or beside a railway's `track`."""
    out = [spot]
    if track is not None:
        near = min(range(len(track)), key=lambda i: metres(spot, track[i]))
        sides = [side for side in (track[near:], track[near::-1]) if len(side) > 4]
        ahead = _off(spot, 2_000 * math.cos(way), 2_000 * math.sin(way))
        beside = pick.uniform(15, 65)
        out += [_off(p, beside, beside) for p in min(sides, key=lambda s: metres(ahead, s[4]))]
        return out[:20]
    way += pick.uniform(-1.3, 1.3)
    while far > 0:
        step = pick.uniform(80, 250)
        out.append(_off(out[-1], step * math.cos(way), step * math.sin(way)))
        way, far = way + pick.gauss(0, 0.25), far - step
    return out


def _tunnel(pick, begin, end):
    """A car that queues before a road tunnel, is not heard in it and drives on as it may."""
    way = math.atan2((end[1] - begin[1]) * math.cos(math.radians(begin[0])), end[0] - begin[0])
    queue, crawl = pick.uniform(200, 1_500), pick.uniform(0.7, 2.4)
    pace = pick.uniform(25, 60) / 3.6
    if pick.random() < 0.5:
        before = _road(pick, begin, way + math.pi, queue)[::-1]
        queue = math.inf
    else:
        before = _road(pick, begin, way + math.pi, pick.uniform(queue + 300, 6_000))[::-1]
    track = min((_track(line) for line in LINES), key=lambda t: min(metres(end, p) for p in t))
    after = _road(pick, end, way, pick.uniform(800, 6_000), pick.choice((None, track)))
    left, moves = sum(metres(a, b) for a, b in pairwise(before)), [(before[0], 0.0)]
    for a, b in pairwise(before):
        speed = crawl if left <= queue else pace
        moves.append((b, metres(a, b) / (speed * pick.uniform(0.6, 1.3))))
        left -= metres(a, b)
    entered = sum(took for _, took in moves)
    moves.append((end, metres(begin, end) / (pick.uniform(8, 60) / 3.6)))
    out_again = sum(took for _, took in moves) + pick.choice((0, 45, 90))
    away = pick.choice((pace, crawl))
    moves += [(b, metres(a, b) / (away * pick.uniform(0.6, 1.3))) for a, b in pairwise(after)]
    trip = _trip(moves, pick)
    heard = [fix for fix in trip if fix.ts / 1000 > out_again]
    return [fix for fix in trip if fix.ts / 1000 < entered] + (
        heard[:1] if pick.random() < 0.3 else heard)


def _track(line):
    return [p for way in line.ways for p in way]


@pytest.mark.parametrize("north", [True, False], ids=["northbound", "southbound"])
@pytest.mark.parametrize("name", TUNNELS)
def test_a_car_that_queued_before_a_harbour_tunnel_hardly_ever_gets_a_ride(name, north):
    pick, guesser = random.Random(152), RideGuesser(LINES)
    at = {stop.key: stop.at for line in LINES for stop in line.stops}
    ends = [_off(at[key], *to) for key, *to in TUNNELS[name]]
    trips = [_tunnel(pick, *(ends if north else ends[::-1])) for _ in range(200)]
    silent = [t for t in trips if any(b.ts - a.ts >= SILENT_MS for a, b in pairwise(t))]
    assert len(silent) >= 150
    assert sum(bool(guesser.guesses(trip)) for trip in trips) <= len(silent) / 20


def test_a_guessed_ride_follows_the_train_that_was_hidden():
    pick = random.Random(152)
    rides = [_ride(pick) for _ in range(200)]
    found = check_guesses([(trip, False) for trip, *_ in rides], LINES)
    assert found["rail"] >= 150 and found["rail, guessed"] >= found["rail"] / 2, found
    assert found["rail, passes within 300 m"] >= 0.9 * found["rail, guessed"], found


def test_a_ride_heard_of_only_outside_the_stations_is_found_with_its_stations():
    pick, right, wrong = random.Random(7), 0, 0
    guesser = RideGuesser(LINES)
    for _ in range(200):
        trip, line, (a, b) = _ride(pick)
        track = [p for way in line.ways[a:b] for p in way]
        inside = [i for i, fix in enumerate(trip) if off_path((fix.lat, fix.lng), track) < 60]
        if not inside:
            continue
        for guess in guesser.guesses([*trip[:inside[0] + 1], *trip[inside[-1]:]]):
            told = [stop.key for ride in guess.rides for stop in ride.stops]
            ok = (told[0], told[-1]) == (line.stops[a].key, line.stops[b].key)
            right, wrong = right + ok, wrong + (not ok)
    assert right >= 60 and wrong <= right / 10, (right, wrong)
