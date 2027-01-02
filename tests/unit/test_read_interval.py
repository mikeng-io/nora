"""The tool interval parser accepts Hong Kong dates and rejects malformed bounds."""

import pytest

from nora.agent.toolkit.interval import parse_interval
from nora.domain.rollup import iso

DAY = 86_400_000
HKT = "Asia/Hong_Kong"


def test_a_date_is_that_hong_kong_day():
    start, end = parse_interval("2026-09-21")
    assert iso(start, HKT) == "2026-09-21T00:00:00+08:00"
    assert end - start == DAY


def test_a_range_of_dates_includes_the_whole_end_day():
    start, end = parse_interval("2026-09-21/2026-09-22")
    assert (iso(start, HKT), iso(end, HKT)) == (
        "2026-09-21T00:00:00+08:00", "2026-09-23T00:00:00+08:00")


def test_a_range_of_times_is_exactly_that_range_and_an_offset_is_honoured():
    start, end = parse_interval("2026-09-21T18:00:00+08:00/2026-09-21T20:30:00+08:00")
    assert end - start == 150 * 60_000
    utc_start, _ = parse_interval("2026-09-21T10:00:00+00:00/2026-09-21T11:00:00Z")
    assert iso(utc_start, HKT) == "2026-09-21T18:00:00+08:00"
    naive, _ = parse_interval("2026-09-21T18:00/2026-09-21T19:00")     # no offset: Hong Kong
    assert iso(naive, HKT) == "2026-09-21T18:00:00+08:00"


def test_a_lone_moment_is_that_instant():
    start, end = parse_interval("2026-09-21T18:00:00+08:00")
    assert end - start == 1


@pytest.mark.parametrize("text", [
    "", "  ", "/", "2026-09-21/", "/2026-09-21", "last week", "2026-13-40",
    "2026-09-22/2026-09-21", "2026-09-21T18:00/2026-09-21T18:00",
    "2026-09-21/2026-09-22/2026-09-23", "99999-01-01",
])
def test_anything_else_is_refused(text):
    with pytest.raises(ValueError):
        parse_interval(text)
