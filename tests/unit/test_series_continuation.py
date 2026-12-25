"""Where a changed series goes on, from the days its earlier version already had."""

from datetime import UTC, datetime, timedelta

from nora.memory.domain.time_trigger import continue_series, decode_time_trigger, with_day

_START = datetime(2026, 11, 2, 13, tzinfo=UTC)
_HOUR = timedelta(hours=1)


def _series(every: str, at: datetime = _START, **rule) -> dict:
    return {"kind": "time", "at": at.isoformat(), "zone": "Asia/Hong_Kong",
            "recurrence": {"every": every, "count": 6, **rule}}


def _sends(value: dict, held: dict, published: dict[datetime, bool], now: datetime):
    """The days still due, and every later one the stored trigger gives after them."""
    carried = continue_series(value, held, published, now)
    assert carried is not None
    trigger = decode_time_trigger(carried.trigger)
    assert trigger is not None
    ahead, index = [], len(carried.due)
    while (at := trigger.occurrence(index)) is not None:
        ahead.append(at)
        index += 1
    return list(carried.due), ahead


def test_several_days_still_due_before_one_that_was_settled_are_each_kept():
    held = _series("hourly")
    published = {_START + n * _HOUR: n == 2 for n in range(3)}
    due, ahead = _sends(held, held, published, _START + 2.5 * _HOUR)
    assert due == [_START, _START + _HOUR]
    assert ahead == [_START + n * _HOUR for n in (3, 4, 5)]


def test_a_series_changed_twice_keeps_the_last_day_of_the_month_it_began_on():
    start = datetime(2027, 1, 31, 1, tzinfo=UTC)
    months = [datetime(2027, month, day, 1, tzinfo=UTC)
              for month, day in ((1, 31), (2, 28), (3, 31), (4, 30), (5, 31), (6, 30))]
    held = _series("monthly", start)
    first = continue_series(held, held, {start: True}, start + timedelta(days=1))
    assert first is not None and first.trigger["at"] == months[1].isoformat()
    restated = with_day({**first.trigger, "recurrence": {"every": "monthly", "count": 5}}, held)
    _, ahead = _sends(restated, first.trigger, {months[1]: True}, months[1] + _HOUR)
    assert ahead == months[2:]


def test_an_hourly_series_made_daily_still_says_the_day_it_is_changed_on():
    evening = _START + 5 * _HOUR
    published = {_START + n * _HOUR: True for n in range(3)}
    due, ahead = _sends(_series("daily", evening, count=2), _series("hourly"), published,
                        _START + 2.5 * _HOUR)
    assert due == []
    assert ahead == [evening, evening + timedelta(days=1)]


def test_a_shorter_interval_does_not_say_the_days_it_was_not_asked_for_then():
    held, daily = _series("daily", interval=2), _series("daily")
    published = {_START: True, _START + timedelta(days=2): True}
    due, ahead = _sends(daily, held, published, _START + timedelta(days=3, hours=1))
    assert due == []
    assert ahead == [_START + timedelta(days=n) for n in (4, 5, 6, 7)]  # six in all


def test_a_new_number_from_a_new_start_is_taken_as_it_is_given():
    held = _series("daily")
    later = _START + timedelta(days=2, hours=1)
    _, ahead = _sends(_series("daily", later, count=2), held, {_START: True},
                      _START + timedelta(days=1))
    assert ahead == [later, later + timedelta(days=1)]


def test_a_running_series_that_is_to_be_said_only_once_is_over_if_that_was_said():
    once = {key: value for key, value in _series("daily").items() if key != "recurrence"}
    assert continue_series(once, _series("daily"), {_START: True}, _START + _HOUR) is None
    kept = continue_series(once, _series("daily"), {_START: False}, _START + _HOUR)
    assert kept is not None and kept.trigger == once
