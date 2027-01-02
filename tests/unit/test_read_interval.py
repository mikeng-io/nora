"""The tool interval parser accepts Hong Kong dates and rejects malformed bounds."""

from zoneinfo import ZoneInfo

import pytest

from nora.agent.toolkit.interval import parse_interval
from nora.domain.rollup import iso
from tests.builders import HONG_KONG

DAY = 86_400_000


def test_a_date_is_that_hong_kong_day():
    start, end = parse_interval("2026-09-21", HONG_KONG)
    assert iso(start, HONG_KONG.key) == "2026-09-21T00:00:00+08:00"
    assert end - start == DAY


def test_a_range_of_dates_includes_the_whole_end_day():
    start, end = parse_interval("2026-09-21/2026-09-22", HONG_KONG)
    assert (iso(start, HONG_KONG.key), iso(end, HONG_KONG.key)) == (
        "2026-09-21T00:00:00+08:00", "2026-09-23T00:00:00+08:00")


def test_a_range_of_times_is_exactly_that_range_and_an_offset_is_honoured():
    start, end = parse_interval("2026-09-21T18:00:00+08:00/2026-09-21T20:30:00+08:00", HONG_KONG)
    assert end - start == 150 * 60_000
    utc_start, _ = parse_interval("2026-09-21T10:00:00+00:00/2026-09-21T11:00:00Z", HONG_KONG)
    assert iso(utc_start, HONG_KONG.key) == "2026-09-21T18:00:00+08:00"
    naive, _ = parse_interval("2026-09-21T18:00/2026-09-21T19:00", HONG_KONG)  # no offset
    assert iso(naive, HONG_KONG.key) == "2026-09-21T18:00:00+08:00"


def test_a_day_with_a_clock_change_is_as_long_as_it_is_there():
    paris = ZoneInfo("Europe/Paris")
    for days, hours in (("2026-03-29", 23), ("2026-10-25", 25), ("2026-10-24/2026-10-25", 49)):
        start, end = parse_interval(days, paris)
        assert end - start == hours * 3_600_000, days


def test_the_last_date_there_is_can_end_an_interval():
    start, end = parse_interval("2026-01-01/9999-12-31", HONG_KONG)
    assert end > start


def test_a_lone_moment_is_that_instant():
    start, end = parse_interval("2026-09-21T18:00:00+08:00", HONG_KONG)
    assert end - start == 1


@pytest.mark.parametrize("text", [
    "", "  ", "/", "2026-09-21/", "/2026-09-21", "last week", "2026-13-40",
    "2026-09-22/2026-09-21", "2026-09-21T18:00/2026-09-21T18:00",
    "2026-09-21/2026-09-22/2026-09-23", "99999-01-01",
])
def test_anything_else_is_refused(text):
    with pytest.raises(ValueError):
        parse_interval(text, HONG_KONG)
