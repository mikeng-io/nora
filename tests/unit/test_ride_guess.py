"""Which silent stretch of a finished trip gets a ride, on two invented lines that cross."""

from __future__ import annotations

from itertools import pairwise

import pytest

from nora.domain.presence import PresenceFix, WireState
from nora.location.domain.rides import RailLine, RailStop, RideGuesser

#: About two kilometres of latitude, two minutes on these trains.
STEP = 0.018


def _line(name: str, *stops: tuple[str, float, float]) -> RailLine:
    spots = [(lat * STEP, lng * STEP) for _, lat, lng in stops]
    return RailLine(
        name={"en": name}, colour="#112233", kmh=60.0,
        stops=tuple(RailStop(key, {"en": key}, at)
                    for (key, *_), at in zip(stops, spots, strict=True)),
        ways=tuple(pairwise(spots)))


NORTH = _line("North", ("n0", 0, 0), ("n1", 1, 0), ("cross", 2, 0), ("n3", 3, 0))
EAST = _line("East", ("cross", 2, 0), ("e1", 2, 1), ("e2", 2, 2))
TWIN = _line("Twin", ("n0", 0, 0), ("n1", 1, 0), ("cross", 2, 0), ("n3", 3, 0))
BESIDE = _line("Beside", ("b0", 0, 0.1), ("b1", -5, 0))


def _fixes(*heard: tuple[float, float, float]) -> list[PresenceFix]:
    """Positions by minute, latitude and longitude, the last two in hundredths of a step."""
    return [PresenceFix(
        circle_id="c", person_id="p", ts=int(minute * 60_000),
        lat=lat * STEP / 100, lng=lng * STEP / 100, accuracy_m=10.0,
        wire_state=WireState.LIVE, recorded_at=0) for minute, lat, lng in heard]


def _told(trip: list[PresenceFix], *lines: RailLine) -> list[list[tuple[str, list[str]]]]:
    return [[(ride.line.name["en"], [stop.key for stop in ride.stops]) for ride in guess.rides]
            for guess in RideGuesser(lines or (NORTH, EAST)).guesses(trip)]


#: On foot to n0, nothing for nine minutes, and on foot from n3.
WALKED = _fixes((0, -5, 0), (1, 0, 0), (10, 300, 0), (11, 305, 0))


def test_a_silence_between_two_stations_is_the_ride_between_them() -> None:
    (guess,) = RideGuesser((NORTH, EAST)).guesses(WALKED)
    assert (guess.from_ms, guess.to_ms) == (60_000, 600_000)
    assert _told(WALKED) == [[("North", ["n0", "n1", "cross", "n3"])]]
    assert guess.rides[0].path == tuple(stop.at for stop in NORTH.stops)


def test_a_ride_the_other_way_goes_the_other_way() -> None:
    back = _fixes((0, 305, 0), (1, 300, 0), (10, 0, 0), (11, -5, 0))
    assert _told(back) == [[("North", ["n3", "cross", "n1", "n0"])]]


def test_a_change_of_line_is_two_rides_that_meet_where_they_changed() -> None:
    trip = _fixes((0, -5, 0), (1, 0, 0), (16, 200, 200), (17, 205, 200))
    assert _told(trip) == [[("North", ["n0", "n1", "cross"]), ("East", ["cross", "e1", "e2"])]]


@pytest.mark.parametrize(("trip", "lines"), [
    (WALKED, (NORTH, TWIN)),
    (WALKED, (NORTH, BESIDE, _line("Far", ("b0", 0, 0.1), ("n3", 3, 0)))),
    (_fixes((0, -5, 0), (1, 0, 0), (4.2, 300, 0), (5, 302, 0)), (NORTH,)),
    (_fixes((0, -5, 0), (1, 0, 0), (30, 300, 0), (31, 305, 0)), (NORTH,)),
    (_fixes((0, -5, 0), (1, 0, 0), (10, 350, 0), (11, 355, 0)), (NORTH,)),
    (_fixes((0, -5, 100), (1, 0, 0), (10, 300, 0), (11, 305, 0)), (NORTH,)),
    (_fixes((0, -5, 0), (1, 0, 0), (10, 300, 0), (11, 300, 50)), (NORTH,)),
    (_fixes((0, -90, 40), (1, -8, 0), (3, 0, 0), (12, 300, 0), (13, 305, 0)), (NORTH,)),
    (_fixes((0, -5, 0), (1, 0, 0), (10, 300, 0), (12, 307, 0), (13, 390, 40)), (NORTH,)),
    (_fixes((1, 0, 0), (10, 300, 0)), (NORTH,)),
    (_fixes((0, -5, 0), (1, 0, 0), (3.9, 100, 0), (5, 105, 0)), (NORTH,)),
    (_fixes((0, -5, 0), (1, 0, 0)), (NORTH,)),
], ids=[
    "two lines on one track", "two stations to begin at", "too quick for a train",
    "far too long", "no station where they came out", "there by road", "away by road",
    "a queue on the road there", "a queue on the road away",
    "nothing said how they went", "no silence", "still under way",
])
def test_a_silence_that_does_not_fit_one_ride_and_no_other_stays_a_gap(
    trip: list[PresenceFix], lines: tuple[RailLine, ...],
) -> None:
    assert _told(trip, *lines) == []


def test_a_train_seen_on_its_track_before_and_after_the_silence_is_no_car() -> None:
    trip = _fixes((0, -60, 0), (1, 0, 0), (7, 300, 0), (8, 360, 0))
    long = _line("Long", ("s", -2, 0), ("n0", 0, 0), ("n3", 3, 0), ("t", 5, 0))
    assert _told(trip, long) == [[("Long", ["n0", "n3"])]]
    assert _told(trip, NORTH) == []
