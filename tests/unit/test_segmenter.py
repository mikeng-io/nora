"""How one person's fixes become stays and trips, on invented points only."""

from __future__ import annotations

import random
from dataclasses import replace
from itertools import pairwise

import pytest

from nora.domain.mobility import HELD_IN_STAY, RawFix, Segmenter, Stay, Trip

_MIN = 60_000
_HOUR = 60 * _MIN
HERE = (22.3000, 114.1700)
THERE = (22.4000, 114.2700)
#: About 330 m from HERE: outside a stay's circle, inside the scatter of a phone at rest.
NEAR = (22.3030, 114.1700)


def _segmenter(open_stay: Stay | None = None, held: list[RawFix] | None = None) -> Segmenter:
    return Segmenter(
        subject_id="p", person_id="p", circle_id="c", radius_m=120, min_dwell_ms=10 * _MIN,
        min_trip_fixes=2, wander_radius_m=400, open_stay=open_stay, held=held or (),
    )


def _fix(minute: float, at: tuple[float, float], *, driving: bool | None = False) -> RawFix:
    ts = int(minute * _MIN)
    return RawFix(id=ts, ts=ts, lat=at[0], lng=at[1], is_driving=driving)


def _rest(start: int, end: int, at: tuple[float, float]) -> list[RawFix]:
    return [_fix(m, at) for m in range(start, end + 1, 5)]


def _fold(fixes: list[RawFix]) -> tuple[list[Stay], list[Trip], Segmenter]:
    segmenter = _segmenter()
    stays: list[Stay] = []
    trips: list[Trip] = []
    for fix in fixes:
        done = segmenter.add(fix)
        stays += done[0]
        trips += done[1]
    return stays, trips, segmenter


def _spans(episodes: list[Stay] | list[Trip]) -> list[tuple[int, int]]:
    return [(e.started_ts // _MIN, e.ended_ts // _MIN) for e in episodes]


@pytest.mark.parametrize("silence", [40, 11 * 60])
def test_silence_never_ends_a_stay(silence):
    back = 30 + silence
    stays, trips, segmenter = _fold([*_rest(0, 30, HERE), *_rest(back, back + 30, HERE)])
    assert (stays, trips) == ([], [])
    assert segmenter.open_stay is not None
    assert _spans([segmenter.open_stay]) == [(0, back + 30)]


def test_over_twelve_hours_of_silence_nothing_is_joined():
    back = 30 + 12 * 60 + 1
    stays, _, segmenter = _fold([*_rest(0, 30, HERE), *_rest(back, back + 30, HERE)])
    assert _spans(stays) == [(0, 30)]
    assert segmenter.open_stay is not None
    assert _spans([segmenter.open_stay]) == [(back, back + 30)]


def test_one_position_elsewhere_is_a_stray_and_two_are_a_departure():
    stray = [*_rest(0, 30, HERE), _fix(32, THERE), *_rest(35, 60, HERE)]
    stays, trips, segmenter = _fold(stray)
    assert (stays, trips) == ([], [])
    assert segmenter.open_stay is not None
    assert _spans([segmenter.open_stay]) == [(0, 60)]

    stays, _, segmenter = _fold([*stray, _fix(62, THERE), _fix(64, THERE)])
    assert _spans(stays) == [(0, 60)]
    assert segmenter.open_stay is None


def test_scatter_at_rest_lengthens_a_stay_and_never_moves_it():
    scattered = [_fix(m, NEAR) for m in range(35, 61, 5)]
    stays, _, segmenter = _fold([*_rest(0, 30, HERE), *scattered])
    stay = segmenter.open_stay
    assert stays == [] and stay is not None
    assert _spans([stay]) == [(0, 60)]
    assert (stay.lat, stay.lng) == pytest.approx(HERE)

    # The same positions while driving are a departure.
    stays, _, _ = _fold([
        *_rest(0, 30, HERE), *(replace(f, is_driving=True) for f in scattered),
    ])
    assert _spans(stays) == [(0, 30)]


@pytest.mark.parametrize("gap", [0, 35])
def test_a_drive_of_hours_is_one_trip_even_across_a_silence(gap):
    minutes = [*range(1, 150), *range(150 + gap, 301 + gap)]
    way = [_fix(35 + m, (HERE[0] + m * 0.002, HERE[1]), driving=True) for m in minutes]
    arrived = 36 + minutes[-1]
    end = (HERE[0] + 0.7, HERE[1])
    stays, trips, segmenter = _fold([
        *_rest(0, 30, HERE), *way, *_rest(arrived, arrived + 15, end),
    ])
    assert _spans(stays) == [(0, 30)]
    assert _spans(trips) == [(36, arrived - 1)]
    assert segmenter.open_stay is not None
    assert segmenter.open_stay.started_ts == arrived * _MIN


def test_a_drive_that_falls_silent_for_half_a_day_ends_where_it_was_last_seen():
    way = [_fix(m, (HERE[0] + m * 0.01, HERE[1]), driving=True) for m in range(5)]
    stays, trips, segmenter = _fold([*way, _fix(4 + 12 * 60 + 1, THERE)])
    assert (stays, _spans(trips)) == ([], [(0, 4)])
    assert [f.ts for f in segmenter.held] == [(4 + 12 * 60 + 1) * _MIN]


def test_a_stay_whose_newest_positions_were_forgotten_goes_on():
    _, _, segmenter = _fold(_rest(0, 20 * 60, HERE))
    left = [f for f in segmenter.held if f.ts <= 5 * _HOUR]
    assert left
    resumed = _segmenter(segmenter.open_stay, left)
    assert resumed.add(_fix(20 * 60 + 30, HERE)) == ([], [])
    assert resumed.open_stay is not None
    assert _spans([resumed.open_stay]) == [(0, 20 * 60 + 30)]


def test_a_stay_of_weeks_holds_no_more_than_its_newest_positions():
    fixes = _rest(0, 21 * 24 * 60, HERE)
    _, _, segmenter = _fold(fixes)
    assert segmenter.held == fixes[-HELD_IN_STAY:]
    assert segmenter.open_stay is not None
    assert (segmenter.open_stay.started_ts, segmenter.open_stay.fix_count) == (0, len(fixes))


def _wandering(seed: int) -> list[RawFix]:
    """Rests, drives, strays and silences in no particular order."""
    rng = random.Random(seed)
    at, minute, out = HERE, 0.0, []
    for _ in range(60):
        kind = rng.choice(["rest", "rest", "drive", "stray", "silence"])
        if kind == "silence":
            minute += rng.choice([35, 300, 800])
        for _ in range({"rest": rng.randint(2, 20), "drive": rng.randint(1, 25)}.get(kind, 1)):
            minute += rng.choice([0.5, 1, 4, 11])
            if kind == "drive":
                at = (at[0] + rng.uniform(-0.01, 0.01), at[1] + rng.uniform(-0.01, 0.01))
            off = 0.02 if kind == "stray" else rng.choice([0, 0.0003, 0.002])
            out.append(_fix(minute, (at[0] + off, at[1]), driving=kind == "drive"))
    return out


@pytest.mark.parametrize("seed", range(8))
def test_nobody_is_in_two_episodes_at_once(seed):
    stays, trips, segmenter = _fold(_wandering(seed))
    assert stays and trips
    if segmenter.open_stay is not None:
        stays.append(segmenter.open_stay)
    spans = sorted((e.started_ts, e.ended_ts) for e in [*stays, *trips])
    assert all(a[1] < b[0] for a, b in pairwise(spans))


@pytest.mark.parametrize("seed", range(8))
def test_a_fold_resumed_after_every_fix_says_what_an_unbroken_one_says(seed):
    fixes = _wandering(seed)
    whole = _fold(fixes)
    stays: list[Stay] = []
    trips: list[Trip] = []
    segmenter = _segmenter()
    for fix in fixes:
        segmenter = _segmenter(segmenter.open_stay, list(segmenter.held))
        done = segmenter.add(fix)
        stays += done[0]
        trips += done[1]
    assert (stays, trips) == whole[:2]
    assert (segmenter.open_stay, segmenter.held) == (whole[2].open_stay, whole[2].held)
