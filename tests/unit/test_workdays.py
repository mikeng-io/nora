"""A workplace is where a working day is spent, not what somebody passes on a day on the way."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from nora.analytics.rollup import MobilityRollup
from nora.domain.mobility import LabelResult, Stay, Trip
from nora.domain.workdays import without_places_passed_through
from nora.testing.mobility import FakeMobilityStore
from tests.unit.test_place_identity import CFG

TZ = "Asia/Hong_Kong"
MONDAY = datetime(2026, 11, 2, tzinfo=ZoneInfo(TZ))
WORK, HOME = LabelResult("work", 0.5, 1), LabelResult("home", 0.5, 1)
SOMEWHERE = LabelResult("unlabeled", 0.0, None)
#: One working day, each leg with its hours; `way` is a trip at 25 km/h, and `silent` one of nine
#: kilometres whose phone was not heard again until its end.
OFFICE = ("home 0:00-8:30, way 8:30-9:00, office 9:00-12:30, lunch 12:30-13:30, "
          "office 13:30-18:00, way 18:00-18:30, home 18:30-23:59")
SILENT = "home 0:00-8:30, silent 8:30-14:00, office 14:00-18:00"
TWO_HALVES = "way 8:30-9:00, office 9:00-13:00, way 13:00-14:00, second 14:00-18:00"
VISITS = ("office 9:00-12:30, way 12:30-13:30, client-1 13:30-15:00, way 15:00-16:00, "
          "client-2 16:00-18:00")
DRIVER = "depot 9:00-12:15, " + ", ".join(
    f"way {hour}:15-{hour}:50, stop-{hour} {hour}:50-{hour + 1}:15" for hour in range(12, 18))
DEPOT_MOST_OF_THE_DAY = "depot 9:00-14:00, way 14:00-15:00, stop 15:00-15:30, way 15:30-18:00"
CALLS = "depot 9:00-12:30, " + ", ".join(
    f"way {hour}:30-{hour}:40, call-{hour} {hour}:40-{hour + 1}:30" for hour in range(12, 18))
IN_AND_OUT = ", ".join(
    f"office {hour}:00-{hour}:50, way {hour}:50-{hour + 1}:00" for hour in range(9, 15))


def _legs(day: str) -> list[tuple[str, timedelta, timedelta]]:
    def at(clock: str) -> timedelta:
        hour, minute = clock.split(":")
        return timedelta(hours=int(hour), minutes=int(minute))

    return [(where, *map(at, hours.split("-")))
            for where, hours in (leg.split(" ") for leg in day.split(", "))]


def _days(*days: str) -> tuple[dict[str, list[Stay]], list[Trip]]:
    """These days one after another from a Monday, over three weeks of working days."""
    stays: dict[str, list[Stay]] = {}
    trips: list[Trip] = []
    dates = [MONDAY + timedelta(days=n) for n in range(21) if n % 7 < 5]
    for n, date in enumerate(dates):
        for where, begins, ends in _legs(days[n % len(days)]):
            span = {"subject_id": "s", "person_id": "s", "circle_id": "c1", **{
                name: int((date + at).timestamp() * 1000)
                for name, at in (("started_ts", begins), ("ended_ts", ends))}}
            if where in ("way", "silent"):
                metres = 9_000 if where == "silent" else (ends - begins).total_seconds() * 7
                trips.append(Trip(**span, distance_m=metres, avg_speed_kmh=25.0, fix_count=45,
                                  corridor=()))
            else:
                stays.setdefault(where, []).append(
                    Stay(**span, lat=22.3, lng=114.1, radius_m=30.0, fix_count=9))
    return stays, trips


@pytest.mark.parametrize(("days", "at_work"), [
    ([OFFICE], {"office"}),
    ([SILENT], {"office"}),
    ([TWO_HALVES], {"office", "second"}),
    ([OFFICE, "second 9:00-18:00"], {"office", "second"}),
    ([VISITS], {"office"}),
    ([DRIVER], set()),
    ([DEPOT_MOST_OF_THE_DAY], {"depot"}),
    ([OFFICE, OFFICE, OFFICE, OFFICE, DRIVER], {"office"}),
    (["office 9:00-13:30", DRIVER], {"office"}),
    ([CALLS], set()),
    ([IN_AND_OUT], {"office"}),
], ids=["an office", "a phone silent till the afternoon", "half days at two offices",
        "days at two offices", "visits to clients after a morning in",
        "a driver who starts at a depot", "most of the day at the depot",
        "one day in five on the way", "every other day on the way", "one short call after another",
        "in and out of one office"])
def test_a_workplace_is_where_a_working_day_is_spent(days, at_work):
    stays, trips = _days(*days)
    could_be = ("office", "second", "depot")
    labels = {where: WORK if where in could_be else HOME if where == "home" else SOMEWHERE
              for where in stays}
    found = without_places_passed_through(
        labels, stays, every=[s for at in stays.values() for s in at], trips=trips, tz_name=TZ)
    assert {where for where, label in found.items() if label.kind == "work"} == at_work
    assert {where: label for where, label in found.items() if where not in could_be} == {
        where: label for where, label in labels.items() if where not in could_be}


async def test_a_phone_silent_at_the_desk_after_a_drive_costs_nobody_their_office():
    store, fixes = FakeMobilityStore(), 0
    heard = [*((8 * 60 + n, 45 - n) for n in range(46)),  # a drive with a position each minute
             (12 * 60 + 50, 3), *((12 * 60 + 55 + 5 * n, 6) for n in range(6)),  # then lunch
             *((14 * 60 + 5 * n, 0) for n in range(49))]
    for date in (MONDAY + timedelta(days=n) for n in range(12) if n % 7 < 5):
        for minute, away in heard:
            at = int((date + timedelta(minutes=minute)).timestamp() * 1000)
            fixes += 1
            await store._seed_fix_for_test(
                id=fixes, person_id="s", ts=at, lat=22.3 + away * 0.002, lng=114.1,
                accuracy_m=40.0, wire_state="live", recorded_at=at)
    now = int((MONDAY + timedelta(days=11, hours=20)).timestamp() * 1000)
    await store._seed_poll_for_test(at_ms=now)
    await MobilityRollup(store=store, config=CFG).run_once(
        subject_id="s", person_ids=["s"], circle_id="c1", through_ms=now)
    places = await store.places_for_subject(subject_id="s")
    trips = await store.trips_for_subject(subject_id="s")
    assert max(trip.ended_ts - trip.started_ts for trip in trips) > 4 * 3_600_000
    assert {round(place.lat, 3): place.kind for place in places}[22.3] == "work"


@pytest.mark.parametrize(("drives_on", "kind"), [(False, "work"), (True, "unlabeled")])
async def test_the_rollup_calls_no_depot_a_workplace_of_somebody_who_drives_the_day(
    drives_on, kind,
):
    store, fixes = FakeMobilityStore(), 0
    for date in (MONDAY + timedelta(days=n) for n in range(12) if n % 7 < 5):
        for step in range(109 if drives_on else 43):  # every five minutes from nine
            at = int((date + timedelta(hours=9, minutes=5 * step)).timestamp() * 1000)
            away = max(0, step - 42) * 0.02
            fixes += 1
            await store._seed_fix_for_test(
                id=fixes, person_id="s", ts=at, lat=22.3 + away, lng=114.1, accuracy_m=40.0,
                wire_state="live", recorded_at=at)
    rollup = MobilityRollup(store=store, config=CFG)
    now = int((MONDAY + timedelta(days=11, hours=20)).timestamp() * 1000)
    for tick in (now, now + 120_000):  # as it is planned, and as it is looked at again
        await store._seed_poll_for_test(at_ms=tick)
        await rollup.run_once(subject_id="s", person_ids=["s"], circle_id="c1", through_ms=tick)
        [depot] = await store.places_for_subject(subject_id="s")
        assert depot.kind == kind
