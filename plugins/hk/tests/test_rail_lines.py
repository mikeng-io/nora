"""The MTR's lines as the plugin gives them, and how the ride guessed from them does on generated
trips whose positions in the middle are hidden."""

from __future__ import annotations

import random
from itertools import pairwise

from nora_hk.plugin import PLUGIN
from nora_hk.transit.rail import rail_lines

from nora.domain.presence import PresenceFix, WireState
from nora.location.domain.rides import RideGuesser, metres, off_path
from scripts.measure_ride_guesses import check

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
            assert way[0] == stop.at and {"zh-Hant", "zh-Hans"} <= set(stop.name)
        assert all(a[-1] == b[0] for a, b in pairwise(line.ways))


def test_a_car_between_two_stations_hardly_ever_gets_a_ride():
    pick = random.Random(152)
    found = check([(_drive(pick), True) for _ in range(300)], LINES)
    assert found["road"] >= 200
    assert found["road, guessed"] <= found["road"] / 20, found


def test_a_guessed_ride_follows_the_train_that_was_hidden():
    pick = random.Random(152)
    rides = [_ride(pick) for _ in range(200)]
    found = check([(trip, False) for trip, *_ in rides], LINES)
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
