"""The day of a plan: what its span tells, and which day the words of a stored note name."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from nora.memory.domain.events import event_in_span
from nora.memory.domain.plan_days import HeldPlan, PlanDay, day_of

ZONE = "Asia/Hong_Kong"
HERE = ZoneInfo(ZONE)
TOLD = datetime(2026, 12, 16, 4, tzinfo=UTC)
NOW = datetime(2026, 12, 20, 4, tzinfo=UTC)


def _at(text: str | None) -> datetime | None:
    return datetime.fromisoformat(f"{text}+08:00") if text else None


@pytest.mark.parametrize(("begins", "ends", "part", "told"), [
    (None, "2026-12-27T23:59:59.999999", None, None),
    ("2026-12-27T00:00", "2026-12-27T23:59:59.999999", "evening",
     {"date": "2026-12-27", "zone": ZONE, "part_of_day": "evening"}),
    ("2026-12-27T00:00", "2026-12-28T00:00", None, {"date": "2026-12-27", "zone": ZONE}),
    ("2026-12-27T00:00", None, None, {"date": "2026-12-27", "zone": ZONE}),
    ("2026-12-27T19:30", "2026-12-27T23:59", None, {"since": "2026-12-27T19:30:00+08:00"}),
    ("2026-12-27T19:30", "2026-12-27T22:00", None,
     {"since": "2026-12-27T19:30:00+08:00", "until": "2026-12-27T22:00:00+08:00"}),
    ("2026-12-27T00:00", "2026-12-29T23:59:59", None,
     {"until": "2026-12-29T23:59:59+08:00", "date": "2026-12-27", "zone": ZONE}),
    ("2026-12-27T19:30", "2026-12-26T23:59", None, {"since": "2026-12-27T19:30:00+08:00"}),
], ids=["only an end", "an evening", "up to midnight", "no end", "an hour", "two hours",
        "three days", "an end before it"])
def test_a_plans_span_tells_its_day_and_no_hour_nobody_said(begins, ends, part, told):
    event = event_in_span(_at(begins), _at(ends), part, ZONE)
    assert (event and event.to_json()) == told


def test_a_plan_of_some_days_is_coming_until_the_last_is_over():
    event = event_in_span(_at("2026-12-27T00:00"), _at("2026-12-29T23:59:59"), None, ZONE)
    assert event.lies_in(_at("2026-12-29T20:00"), None)
    assert not event.lies_in(_at("2026-12-30T00:00"), None)


def _read(text: str, first: str, words: str, *, last: str | None = None, told=TOLD, ends=None,
          part=None):
    held = HeldPlan("u", "dinner", text, told, _at(ends), ())
    return day_of(held, {"first_day": first, "last_day": last or first, "words": words,
                         "part_of_day": part}, NOW, HERE)


@pytest.mark.parametrize(("words", "day"), [
    ("27 December", "2026-12-27"), ("12/27", "2026-12-27"), ("12月27日", "2026-12-27"),
    ("the 27th", "2026-12-27"), ("2027-01-03", "2027-01-03"), ("3 January", "2027-01-03"),
    ("9 May 2027", "2027-05-09"),
])
def test_a_day_the_words_name_is_the_plans_day(words, day):
    found = _read(f"Dinner on {words}, no place yet.", day, words, part="evening")
    assert isinstance(found, PlanDay), found
    first = datetime.combine(date.fromisoformat(day), datetime.min.time(), HERE)
    assert (found.valid_from, found.part_of_day) == (first, "evening")
    assert found.valid_to == first + timedelta(days=1) - timedelta(microseconds=1)


@pytest.mark.parametrize(("words", "day", "why"), [
    ("14 December", "2026-12-14", "its day has passed"),
    ("14 December", "2027-12-14", "not clear which day they mean"),
    ("the 14th", "2027-01-14", "not clear which day they mean"),
    ("the 18th", "2026-12-18", "its day has passed"),
    ("3/4", "2027-04-03", "not clear which day they mean"),
    ("next week", "2026-12-22", "no day in its words"),
    ("27 December", "2027-01-27", "no day in its words"),
    ("27 December", "2026-12-28", "no day in its words"),
], ids=["past", "past, as next year's", "past, as next month's", "past since it was told",
        "either way round", "no day", "another month", "another day"])
def test_a_day_that_is_past_or_unclear_is_never_made_one_to_come(words, day, why):
    assert _read(f"Dinner on {words}, no place yet.", day, words) == why


def test_a_day_of_the_next_month_counts_where_it_is_the_nearest():
    late = datetime(2026, 12, 19, 4, tzinfo=UTC)
    found = _read("Dinner on the 3rd.", "2027-01-03", "the 3rd", told=late)
    assert isinstance(found, PlanDay) and found.valid_from == _at("2027-01-03T00:00")


def test_a_day_needs_the_notes_own_words_and_agrees_with_the_end_it_has():
    text = "The trip is from 27 to 29 December."
    assert _read(text, "2026-12-27", "27 December") == "no day in its words"
    trip = _read(text, "2026-12-27", "27 to 29 December", last="2026-12-29", part="noon")
    assert (trip.valid_from, trip.part_of_day) == (_at("2026-12-27T00:00"), None)
    assert trip.valid_to == _at("2026-12-29T23:59:59.999999")
    ends = "2026-12-29T18:00"
    assert _read(text, "2026-12-27", "27 to 29 December", last="2026-12-29", ends=ends,
                 ).valid_to == _at(ends)
    assert _read(text, "2026-12-27", "27 to 29 December", last="2026-12-29",
                 ends="2026-12-30T18:00") == "it is said to end on another day"
    assert day_of(HeldPlan("u", "x", text, TOLD, None, ()), None, NOW, HERE) == "not answered"
