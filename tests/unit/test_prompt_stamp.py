"""The transcript and read tools use the same local minute and offset."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from nora.app.fire import proactive_occasion
from nora.domain.prompt import stamp
from tests.unit.test_fire_path import _proactive_row

HKT = timezone(timedelta(hours=8), "HKT")
NOW = datetime(2026, 9, 25, 10, 0, tzinfo=HKT)   # a Friday morning


def _ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def test_the_reader_sees_the_local_offset():
    last_night = datetime(2026, 9, 24, 21, 14, tzinfo=HKT)

    assert stamp(_ms(last_night), NOW) == "2026-09-24T21:14+08:00"


def test_the_day_is_the_local_one_not_utcs():
    """00:30 HKT on the 25th is 16:30 UTC on the 24th. Rendered in UTC it
    would sit on the wrong day, which is exactly the question «yesterday?»."""
    after_midnight = datetime(2026, 9, 24, 16, 30, tzinfo=UTC)

    assert stamp(_ms(after_midnight), NOW) == "2026-09-25T00:30+08:00"


def test_stamps_do_not_age_with_the_read():
    for back in (timedelta(seconds=30), timedelta(minutes=45),
                 timedelta(hours=30), timedelta(days=5)):
        ts = _ms(NOW - back)
        assert stamp(ts, NOW) == stamp(ts, NOW + timedelta(days=1))


def test_a_proactive_turn_dates_its_note_in_the_zone_it_is_given():
    row = _proactive_row(created_at=datetime(2026, 9, 1, 2, tzinfo=UTC),
                         due_at=datetime(2026, 9, 1, 14, tzinfo=UTC))
    event = proactive_occasion([row], ZoneInfo("America/Sao_Paulo"))
    assert "decided 31 Aug 23:00, for 1 Sep 11:00" in event.header(None, row.due_at)
