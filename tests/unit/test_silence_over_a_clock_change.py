"""A silence is raised on the day after it, however long that day is."""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast
from zoneinfo import ZoneInfo

import pytest

from nora.analytics.units import UnitConfig, UnitRollups
from nora.domain.rollup_unit import MessageFact, daybooks

BERLIN = ZoneInfo("Europe/Berlin")


def _at(month: int, day: int, hour: int, minute: int = 0) -> int:
    return int(datetime(2026, month, day, hour, minute, tzinfo=BERLIN).timestamp() * 1000)


@pytest.mark.parametrize(("heard", "looked_at", "raised"), [
    ((10, 23), (10, 25, 23, 30), True),  # 24 and a half hours into a day of 25
    ((3, 27), (3, 29, 23, 30), True),  # the last hour of a day of 23
    ((3, 27), (3, 30, 0, 30), False),  # the day after it, 23 and a half hours on
])
def test_only_the_day_after_a_silence_raises_it(heard, looked_at, raised) -> None:
    at = _at(*looked_at)
    books = daybooks(
        "u", ("a",), stays=[], found=[], outings_found=[],
        messages=[MessageFact(1, "a", "r", _at(*heard, 12))],
        reactions=[], as_of_ms=at, tz_name=BERLIN.key)
    unit = UnitRollups(
        store=cast(Any, None), units=(), people={},
        config=UnitConfig(tz_name=BERLIN.key, deviation_silence_days=1))
    assert [d.kind for d in unit._deviations("u", ("a",), at, books)] == ["silence"] * raised
