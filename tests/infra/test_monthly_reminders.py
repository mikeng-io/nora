"""A monthly or yearly reminder says its day of the month, and a change keeps the day it had."""

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import INTENTION
from tests.infra.test_changed_series import _admitted
from tests.infra.test_changed_series import series as series
from tests.infra.test_retrieval_scope import scenario as scenario

_LONDON = ZoneInfo("Europe/London")
_HOUR = timedelta(hours=1)


def _at(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 9, tzinfo=_LONDON).astimezone(UTC)


def _days(year: int, *days: tuple[int, int]) -> list[date]:
    return [date(year, month, number) for number, month in days]


async def _says(world, days):
    """Look before each of these days and on it, and find it said on them and on no other."""
    said = len(world.said)
    for at in map(_at, days):
        await world.look(at - _HOUR)  # a wrong earlier day would be said here
        await world.look(at)
    assert world.said[said:] == [_at(day) for day in days]


async def _opened(series, start, **rule):
    return await series(start=_at(start).astimezone(_LONDON), **{
        "every": "monthly", "until": "2040-01-01T00:00:00+00:00", **rule})


async def _month_end(series, *said):
    world = await _opened(series, date(2027, 1, 31))
    await _says(world, _days(2027, (31, 1), *said))
    return world


async def _changed(world, on, at=None, *, omitted=False, **rule):
    """Change it at noon on `on`; `omitted` leaves its day out, as a writer may."""
    world.now = _at(on) + 3 * _HOUR
    trigger = {"recurrence": rule}
    if at is not None:
        trigger["at"] = _at(at).isoformat()
    if omitted:
        held = (await world.held())["trigger"]
        trigger = {**held, **trigger}
        trigger["recurrence"] = {k: v for k, v in {**held["recurrence"], **rule}.items()
                                 if k not in ("day", "anchor", "offset")}
        return await world.write(trigger, op="revise", base=world.base, content="Pay the new rent")
    return await world.revise(trigger)


async def test_a_month_end_reminder_made_the_thirtieth_stays_on_the_thirtieth(series):
    world = await _month_end(series, (28, 2), (31, 3))
    note = await _admitted(_changed(world, date(2027, 4, 10), date(2027, 4, 30), day=30))
    assert "Friday 2027-04-30" in note and "on day 30" in note
    await _says(world, _days(2027, (30, 4), (30, 5), (30, 6), (30, 7)))


async def test_new_words_and_the_next_date_restated_leave_it_at_the_month_end(series):
    world = await _month_end(series, (28, 2), (31, 3))
    note = await _admitted(
        _changed(world, date(2027, 4, 10), date(2027, 4, 30), omitted=True))
    assert "on day 31 or the last of a shorter month" in note
    await _says(world, _days(2027, (30, 4), (31, 5), (30, 6)))


@pytest.mark.parametrize("omitted", [False, True], ids=["day-stated", "day-left-out"])
async def test_a_month_end_reminder_changed_and_then_made_two_monthly_stays_at_the_month_end(
    series, omitted,
):
    world = await _month_end(series)
    await _admitted(_changed(world, date(2027, 2, 5), omitted=omitted))
    await _admitted(_changed(world, date(2027, 2, 6), omitted=omitted, interval=2))
    await _says(world, _days(2027, (28, 2), (30, 4), (30, 6), (31, 8)))


@pytest.mark.parametrize(("day", "after"), [
    (30, _days(2027, (30, 4), (30, 5), (30, 6))), (31, _days(2027, (30, 4), (31, 5), (30, 6))),
], ids=["that-day", "last-day"])
async def test_a_reminder_begun_on_the_last_day_of_a_short_month_is_asked_about(
    series, day, after,
):
    world = await _opened(series, date(2027, 4, 15))
    held = world.base
    trigger = {**(await world.held())["trigger"], "at": _at(date(2027, 4, 30)).isoformat()}
    del trigger["recurrence"]["day"]
    for change in ({"op": "open"}, {"op": "revise", "base": held}):
        world.now = _at(date(2027, 4, 10))
        refused = await world.write(trigger, content="Pay the rent", **change)
        assert (refused["reason"], refused["field"]) == ("no_day", "trigger.recurrence.day")
        assert "31 for the last day of every month" in refused["note"]
    trigger["recurrence"]["day"] = day
    await _admitted(world.write(trigger, op="revise", base=held, content="Pay the rent"))
    await _says(world, after)


async def test_a_yearly_reminder_on_a_leap_day_comes_back_to_it_after_a_change(series):
    world = await _opened(series, date(2028, 2, 29), every="yearly")
    assert (await world.held())["trigger"]["recurrence"]["day"] == 29
    await _says(world, [date(2028, 2, 29)])
    await _admitted(_changed(world, date(2028, 5, 1)))
    await _says(world, [date(2029, 2, 28)])
    await _admitted(_changed(world, date(2029, 5, 1), omitted=True))
    await _says(world, [date(2030, 2, 28), date(2031, 2, 28), date(2032, 2, 29)])


async def test_a_yearly_reminder_at_the_end_of_a_short_month_is_set_without_a_question(series):
    world = await _opened(series, date(2027, 4, 30), every="yearly")
    await _says(world, [date(2027, 4, 30), date(2028, 4, 30)])


@pytest.mark.parametrize(("until", "once"), [("2027-12-26", True), ("2036-12-26", False)])
async def test_a_series_that_ends_before_its_second_time_is_told_to_come_due_once(
    series, until, once,
):
    world = await _opened(series, date(2027, 4, 15))
    trigger = {**(await world.held())["trigger"], "recurrence": {
        "every": "yearly", "until": f"{until}T00:00:00+00:00"}}
    note = await _admitted(world.write(trigger, content="Renew the lease"))
    assert ("once before its end, on Thursday 2027-04-15" in note) is once
    assert ("then yearly on day 15" in note) is not once


async def test_an_ordinary_monthly_reminder_is_set_and_moved_without_a_question(series):
    world = await _opened(series, date(2027, 4, 15))
    assert (await world.held())["trigger"]["recurrence"]["day"] == 15
    await _says(world, _days(2027, (15, 4), (15, 5)))
    await _admitted(_changed(world, date(2027, 6, 1), date(2027, 6, 12), omitted=True))
    await _says(world, _days(2027, (12, 6), (12, 7)))


async def test_a_day_the_first_date_is_not_on_is_refused(series):
    world = await _opened(series, date(2027, 4, 15))
    refused = await _changed(world, date(2027, 4, 1), date(2027, 4, 15), day=30)
    assert (refused["reason"], refused["field"]) == ("invalid_field", "trigger.recurrence.day")
    assert "start on that day" in refused["note"]


@pytest.mark.parametrize(("stored", "after"), [
    ({"at": date(2027, 1, 31)}, _days(2027, (28, 2), (31, 3), (30, 4))),
    ({"at": date(2027, 2, 28), "anchor": date(2027, 1, 31), "offset": 1},
     _days(2027, (28, 2), (31, 3), (30, 4))),
    ({"at": date(2027, 2, 28)}, _days(2027, (28, 2), (28, 3), (28, 4))),
], ids=["start", "anchor", "short-month-start"])
@pytest.mark.parametrize("changed", [False, True], ids=["left-alone", "changed"])
async def test_a_reminder_stored_without_its_day_takes_it_from_what_it_holds(
    series, stored, after, changed,
):
    world = await _opened(series, date(2027, 1, 31))
    if stored["at"].month == 1:
        await _says(world, _days(2027, (31, 1)))
    rule = {key: value for key, value in (await world.held())["trigger"]["recurrence"].items()
            if key != "day"}
    rule |= {"anchor": _at(stored["anchor"]).isoformat(), "offset": 1} if "anchor" in stored else {}
    async with world.scenario.engine.begin() as conn:
        await conn.execute(sa.update(INTENTION).where(INTENTION.c.id == world.base).values(trigger={
            "kind": "time", "at": _at(stored["at"]).isoformat(), "zone": "Europe/London",
            "recurrence": rule}))
    if changed:
        await _admitted(_changed(world, date(2027, 2, 5), omitted=True))
        assert (await world.held())["trigger"]["recurrence"]["day"] == after[1].day
    await _says(world, after)
