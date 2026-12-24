"""What a trip's two ends are called, and how a time of access is joined and cut."""

from __future__ import annotations

from dataclasses import replace

from nora.domain.mobility import DWELL_CAP_MS
from nora.domain.past_days import Episodes, Readings, StayRow, TripRow
from nora.domain.presence import WireState
from nora.location.domain.days import (
    Allowed,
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
BOB = PastPerson("bob", "Bob", ("bob",), frozenset({"c1"}), (), frozenset())
ALWAYS = Allowed((Grant("c1", "family", 0, END),), ())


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
          allowed: Allowed = ALWAYS) -> PastDays:
    return past_days({"bob": BOB}, {"bob": Told(allowed.grants, allowed.grants, ())},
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


def test_a_trip_that_access_covers_only_in_part_is_not_shown_at_all() -> None:
    partly = Allowed((Grant("c1", "family", 0, 80 * MINUTE),), ())
    found = _read((_stay(0, 60, "Gym"),), (_trip(65, 90),), partly)
    assert (found.trips, len(found.stays)) == ((), 1)


def test_what_was_allowed_before_positions_were_kept_becomes_unknown() -> None:
    assert ALWAYS.kept_from(60 * MINUTE) == Allowed(
        (Grant("c1", "family", 60 * MINUTE, END),), ((0, 60 * MINUTE),))
    assert ALWAYS.kept_from(-1) == ALWAYS


def test_only_a_quiet_of_the_granted_circle_and_unit_and_inside_the_grant_is_told() -> None:
    always = ((0, END),)
    mine, other_unit, other_circle = (
        ("bob", "c1", "family"), ("bob", "c1", "work"), ("bob", "c2", "family"))
    allowed = Allowed((Grant("c1", "family", 100, 200),), ())
    times = told(allowed, BOB, Readings(
        states={("bob", "c1"): ((0, WireState.LIVE),)}, polled={"c1": always},
        seen=dict.fromkeys((mine, other_unit, other_circle), always),
        quiet={mine: ((90, 110), (120, 160), (190, 201)), other_unit: ((130, 140),),
               other_circle: ((130, 140),)}))
    assert times.quiet == ((120, 160),)


def test_a_quiet_after_a_leg_that_is_not_told_is_not_told() -> None:
    def quiet(hidden: bool) -> list[int | None]:
        found = past_days(
            {"bob": BOB}, {"bob": Told(ALWAYS.grants, ALWAYS.grants, (), (
                (60 * MINUTE, 95 * MINUTE),))},
            Episodes((replace(_stay(0, 60, "Gym"), held=hidden), _stay(95, 200, "Office")), (),
                     {"bob": 2 * END}), from_ms=0, to_ms=END, now_ms=2 * END)
        return [stay.quiet_from for stay in found.stays]

    assert (quiet(False), quiet(True)) == ([None, 60 * MINUTE], [None])


def test_whoever_is_near_only_one_of_two_is_not_with_both() -> None:
    """Ann and Cid each stand 100 metres from Bob, on either side."""
    def shown(who: str, start: int, end: int, lat: float) -> ShownStay:
        row = replace(_stay(start, end, "Park"), lat=lat)
        return ShownStay(who, replace(BOB, person_id=who), None, row.started_ms, row.ended_ms, row)

    met = together(
        [shown("ann", 0, 60, -0.0009), shown("bob", 0, 90, 0.0), shown("cid", 30, 90, 0.0009),
         shown("dan", 55, 90, 0.0)], radius_m=150.0, min_overlap_ms=10 * MINUTE)
    assert sorted((tuple(p.person_id for p in m.people), m.from_ms // MINUTE, m.to_ms // MINUTE)
                  for m in met) == [
        (("ann", "bob"), 0, 60), (("bob", "cid"), 30, 55), (("bob", "cid", "dan"), 55, 90)]
