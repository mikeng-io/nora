"""What a trip's two ends are called, and how the time that may be told is joined and cut."""

from __future__ import annotations

from dataclasses import replace

import pytest

from nora.domain.mobility import DWELL_CAP_MS
from nora.domain.past_days import Episodes, Readings, StayRow, TripRow
from nora.domain.presence import WireState
from nora.location.domain.days import (
    Grant,
    PastDays,
    PastPerson,
    ShownStay,
    Told,
    past_days,
    together,
    told,
)

MINUTE = 60_000
END = 600 * MINUTE
BOB = PastPerson("bob", "Bob", ("bob",), frozenset({"c1"}), frozenset({"family"}))
ALWAYS = (Grant("c1", "family", 0, END),)


def _at(start: int, end: int) -> dict[str, object]:
    return {"person_id": "bob", "circle_id": "c1", "unit": "family",
            "started_ms": start * MINUTE, "ended_ms": end * MINUTE,
            "seen_from": start * MINUTE, "seen_to": end * MINUTE, "held": False}


def _stay(start: int, end: int, name: str) -> StayRow:
    return StayRow(**_at(start, end), lat=0.0, lng=0.0, radius_m=50.0, saved_id=name,  # type: ignore[arg-type]
                   saved_name=name)


def _trip(start: int, end: int) -> TripRow:
    return TripRow(**_at(start, end), id=f"trip-{start}")  # type: ignore[arg-type]


def _read(stays: tuple[StayRow, ...], trips: tuple[TripRow, ...],
          grants: tuple[Grant, ...] = ALWAYS) -> PastDays:
    return past_days({"bob": BOB}, {"bob": Told(grants, grants, ())},
                     Episodes(stays, trips, {"bob": 2 * END}),
                     from_ms=0, to_ms=END, now_ms=2 * END)


def _ends(found: PastDays) -> list[tuple[str | None, str | None]]:
    return [(t.from_place and t.from_place.name, t.to_place and t.to_place.name)
            for t in found.trips]


def test_a_trip_is_named_by_the_stays_it_joins() -> None:
    found = _read((_stay(0, 60, "Gym"), _stay(95, 200, "Office")), (_trip(65, 90),))
    assert _ends(found) == [("Gym", "Office")]


def test_a_trip_after_an_unobserved_time_does_not_say_where_it_began() -> None:
    cap = DWELL_CAP_MS // MINUTE
    found = _read((_stay(0, 60, "Gym"), _stay(200, 300, "Office")), (_trip(62 + cap, 199),))
    assert _ends(found) == [(None, "Office")]


def test_a_short_stop_between_two_trips_is_no_known_place() -> None:
    found = _read((_stay(0, 60, "Gym"), _stay(90, 200, "Office")), (_trip(61, 70), _trip(75, 89)))
    assert _ends(found) == [("Gym", None), (None, "Office")]


def test_a_trip_that_was_shared_only_in_part_is_not_shown_at_all() -> None:
    partly = (Grant("c1", "family", 0, 80 * MINUTE),)
    found = _read((_stay(0, 60, "Gym"),), (_trip(65, 90),), partly)
    assert (found.trips, len(found.stays)) == ((), 1)


@pytest.mark.parametrize(("kept", "unknown"), [(60 * MINUTE, ((0, 60 * MINUTE),)), (-1, ())])
def test_what_was_shared_before_positions_were_kept_is_unknown(
    kept: int, unknown: tuple[tuple[int, int], ...],
) -> None:
    shared = Readings({("bob", "c1"): ((0, WireState.LIVE),)}, {"c1": ((0, END),)}, {})
    found = told(BOB, shared, (0, END), kept_ms=kept)
    assert (found.grants, found.unknown) == (
        (Grant("c1", "family", max(kept, 0), END),), unknown)


@pytest.mark.parametrize(("begins", "expected"), [
    (89, None), (90, 60 * MINUTE), (200, 60 * MINUTE)])
def test_a_leg_says_since_when_nobody_was_seen_from_half_an_hour_on(
    begins: int, expected: int | None,
) -> None:
    """Whatever the reason: the stay in between that waits for a rebuild is one."""
    held = replace(_stay(70, 80, "Shop"), held=True)
    found = past_days(
        {"bob": BOB}, {"bob": Told(ALWAYS, ALWAYS, ())},
        Episodes((_stay(0, 60, "Gym"), held, _stay(begins, 300, "Office")), (),
                 {"bob": 2 * END}), from_ms=0, to_ms=END, now_ms=2 * END)
    assert [stay.unseen_from for stay in found.stays] == [None, expected]


def test_whoever_is_near_only_one_of_two_is_not_with_both() -> None:
    """Ann and Cid each stand 100 metres from Bob, on either side."""
    def shown(who: str, start: int, end: int, lat: float) -> ShownStay:
        row = replace(_stay(start, end, "Park"), lat=lat)
        return ShownStay(who, replace(BOB, person_id=who), None, row.started_ms, row.ended_ms, row)

    met = together(
        [shown("ann", 0, 60, -0.0009), shown("bob", 0, 90, 0.0), shown("cid", 30, 90, 0.0009),
         shown("dan", 55, 90, 0.0)], among=[frozenset({"ann", "bob", "cid", "dan"})],
        radius_m=150.0, min_overlap_ms=10 * MINUTE)
    assert sorted((tuple(p.person_id for p in m.people), m.from_ms // MINUTE, m.to_ms // MINUTE)
                  for m in met) == [
        (("ann", "bob"), 0, 60), (("bob", "cid"), 30, 55), (("bob", "cid", "dan"), 55, 90)]
