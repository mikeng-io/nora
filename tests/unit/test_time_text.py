"""A time kept as milliseconds, as she reads it."""

from __future__ import annotations

from zoneinfo import ZoneInfo

import pytest

from nora.domain.time_text import local_ms

ZONE = ZoneInfo("Asia/Tokyo")


def test_milliseconds_are_told_in_the_zone_with_its_offset() -> None:
    assert local_ms(0, ZONE) == "1970-01-01T09:00+09:00"


@pytest.mark.parametrize("ts_ms", [10**18, -(10**18), 253_402_300_799_000])
def test_milliseconds_that_are_no_time_are_told_as_unknown(ts_ms: int) -> None:
    assert local_ms(ts_ms, ZONE) == "unknown"
