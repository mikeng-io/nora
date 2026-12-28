"""The recurrence calendar (DEC-85) — `occurrence_at` / `plan_successor`.

WHY THIS IS A SEPARATE FILE FROM THE CONTRACT SUITE
---------------------------------------------------
`tests/contract/test_reminder_store_contract.py` holds both stores to the same
chain; this holds the ARITHMETIC they both call to the calendar. The split
matters because the interesting inputs here — a spring-forward gap, 29 February,
the 31st of a short month, a three-day outage — are properties of dates rather
than of storage, and expressing each one as a stored row would be four extra
Postgres round trips to assert something neither store is responsible for.

Every case below is a date the naive implementation gets wrong:
`due_at + timedelta(days=1)` walks an hour at every DST boundary, and stepping
from the previous occurrence instead of from the series anchor turns a monthly
reminder set on the 31st into one that fires on the 28th forever.
"""

from __future__ import annotations

import itertools
import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from nora.domain.reminders import (
    MAX_INTERVAL,
    MIN_PERIOD_SECONDS,
    UNIT_SECONDS,
    NaiveDatetimeError,
    Recurrence,
    RecurrenceRule,
    Reminder,
    ReminderState,
    Series,
    UnknownRecurrenceZoneError,
    occurrence_at,
)

HK = "Asia/Hong_Kong"
NY = "America/New_York"
SERIES = uuid.UUID("22222222-2222-5222-9222-222222222222")


def _rule(every: Recurrence, *, tz: str = HK, count: int = 12, until=None):
    return RecurrenceRule(every=every, tz=tz, count=count, until=until)


def _local(zone: str, *args: int) -> datetime:
    """A wall clock in `zone`, as the instant it names."""
    return datetime(*args, tzinfo=ZoneInfo(zone))  # type: ignore[arg-type]


def _reminder(*, anchor: datetime, rule: RecurrenceRule, occurrence: int = 0):
    return Reminder(
        id=uuid.uuid5(SERIES, str(occurrence)),
        requester_person_id="miles", platform="signal",
        conversation_id="conv-1", conversation_type="group", text="食藥",
        created_at=anchor - timedelta(days=1),
        due_at=occurrence_at(anchor=anchor, rule=rule, index=occurrence),
        state=ReminderState.PENDING, fired_at=None, outcome=None,
        series=Series(
            id=SERIES, anchor_at=anchor, occurrence=occurrence, rule=rule,
        ),
    )


# ── the type refuses what it cannot honour ───────────────────────────────────

def test_a_rule_cannot_be_unbounded():
    """`count` is required and >= 1, so «repeats forever» is not a value.

    This is the cap that cannot be forgotten: every other bound in this feature
    is a check somebody has to remember to make, and a check can be skipped by
    a new call site. A required field cannot.
    """
    with pytest.raises(ValueError):
        RecurrenceRule(every=Recurrence.DAILY, tz=HK, count=0)
    with pytest.raises(TypeError):
        RecurrenceRule(every=Recurrence.DAILY, tz=HK)  # type: ignore[call-arg]


def test_a_rule_is_never_the_none_recurrence():
    """`Recurrence.NONE` and a `RecurrenceRule` are two spellings of two
    different things, and allowing both would make «does this repeat?» a
    question with two answers that can disagree. A one-shot is `series=None`."""
    with pytest.raises(ValueError):
        RecurrenceRule(every=Recurrence.NONE, tz=HK, count=3)


def test_an_unresolvable_zone_is_refused_rather_than_guessed():
    """The same argument `NaiveDatetimeError` makes about a naive datetime: a
    recurrence's whole promise is a LOCAL wall clock, so a zone that does not
    resolve has no honest fallback — UTC, the host zone and a fixed +08:00 are
    all instants the requester never named."""
    with pytest.raises(UnknownRecurrenceZoneError):
        RecurrenceRule(every=Recurrence.DAILY, tz="Mars/Olympus", count=3)


def test_an_until_bound_must_be_timezone_aware():
    with pytest.raises(NaiveDatetimeError):
        RecurrenceRule(
            every=Recurrence.DAILY, tz=HK, count=3,
            until=datetime(2026, 10, 11, 9, 0),
        )


def test_a_row_outside_its_own_series_bound_cannot_exist():
    """`occurrence < count`, checked where the two meet. A row at index 5 of a
    3-occurrence series is a row whose successor logic is already past its end
    — it would read as a series that quietly stopped rather than as the
    corruption it is."""
    rule = _rule(Recurrence.DAILY, count=3)
    with pytest.raises(ValueError):
        Series(id=SERIES, anchor_at=_local(HK, 2026, 8, 8, 9), occurrence=3,
               rule=rule)


# ── the wall clock a recurrence keeps ────────────────────────────────────────

def test_a_daily_occurrence_keeps_its_local_time_across_spring_forward():
    """08:00 local on both sides — 13:00 UTC then 12:00 UTC.

    2026-03-08 is the US spring-forward. `anchor + timedelta(days=1)` gives
    13:00 UTC, which is 09:00 EDT: an hour late, on the first day, and an hour
    late for the rest of the series. THAT is the defect this rule exists to
    prevent, and it is invisible in Hong Kong, which has had no DST since 1979.
    """
    rule = _rule(Recurrence.DAILY, tz=NY)
    anchor = _local(NY, 2026, 3, 7, 8, 0)
    assert anchor == datetime(2026, 3, 7, 13, 0, tzinfo=UTC)

    after = occurrence_at(anchor=anchor, rule=rule, index=1)

    assert after == datetime(2026, 3, 8, 12, 0, tzinfo=UTC)
    assert after.astimezone(ZoneInfo(NY)).hour == 8
    assert after - anchor == timedelta(hours=23)


def test_a_daily_occurrence_keeps_its_local_time_across_autumn_back():
    """The other direction: a 25-hour step, same 08:00 local."""
    rule = _rule(Recurrence.DAILY, tz=NY)
    anchor = _local(NY, 2026, 10, 31, 8, 0)

    after = occurrence_at(anchor=anchor, rule=rule, index=1)

    assert after.astimezone(ZoneInfo(NY)).hour == 8
    assert after - anchor == timedelta(hours=25)


def test_a_local_time_that_does_not_exist_shifts_forward_rather_than_vanishing():
    """02:30 on a spring-forward morning is a wall clock that never happens.

    Resolved through the offset in force BEFORE the transition (`fold=0`), so
    the occurrence lands at 03:30 local — an hour late, once, and never
    skipped. A skipped occurrence is a reminder that silently did not happen,
    which is the one outcome this feature cannot produce quietly.
    """
    rule = _rule(Recurrence.DAILY, tz=NY)
    anchor = _local(NY, 2026, 3, 7, 2, 30)

    after = occurrence_at(anchor=anchor, rule=rule, index=1)

    local = after.astimezone(ZoneInfo(NY))
    assert (local.year, local.month, local.day) == (2026, 3, 8)
    assert (local.hour, local.minute) == (3, 30)


def test_a_local_time_that_exists_twice_fires_once_at_the_first():
    """01:30 happens twice on an autumn-back morning. `fold=0` takes the FIRST,
    so it fires once, earlier — never twice, which is what a `fold`-blind
    implementation that generated both would do."""
    rule = _rule(Recurrence.DAILY, tz=NY)
    anchor = _local(NY, 2026, 10, 31, 1, 30)

    after = occurrence_at(anchor=anchor, rule=rule, index=1)

    local = after.astimezone(ZoneInfo(NY))
    assert (local.hour, local.minute) == (1, 30)
    # EDT (-4) is the first of the two; EST (-5) would be an hour later in UTC.
    assert after == datetime(2026, 11, 1, 5, 30, tzinfo=UTC)


# ── month and year arithmetic ────────────────────────────────────────────────

def test_a_monthly_reminder_set_on_the_31st_clamps_and_then_recovers():
    """31 Jan → 28 Feb → 31 Mar → 30 Apr → 31 May.

    The recovery is the point, and it is only possible because every occurrence
    is computed from the ANCHOR. Stepping from the previous occurrence, 28 Feb
    + 1 month is 28 Mar, and the reminder spends the rest of the year on the
    28th — a monthly reminder that silently moved three days.
    """
    rule = _rule(Recurrence.MONTHLY, count=6)
    anchor = _local(HK, 2026, 1, 31, 9, 0)

    days = [
        occurrence_at(anchor=anchor, rule=rule, index=i)
        .astimezone(ZoneInfo(HK)).date()
        for i in range(5)
    ]

    assert [d.isoformat() for d in days] == [
        "2026-01-31", "2026-02-28", "2026-03-31", "2026-04-30", "2026-05-31",
    ]


def test_a_yearly_reminder_on_29_february_returns_on_the_next_leap_year():
    """29 Feb 2028 → 28 Feb 2029/2030/2031 → 29 Feb 2032.

    Clamping is what keeps the three non-leap years from being skipped, and the
    anchor is what brings the fourth back to the 29th. Chained clamping loses
    the 29th permanently after the first non-leap year.
    """
    rule = _rule(Recurrence.YEARLY, count=6)
    anchor = _local(HK, 2028, 2, 29, 9, 0)

    days = [
        occurrence_at(anchor=anchor, rule=rule, index=i)
        .astimezone(ZoneInfo(HK)).date().isoformat()
        for i in range(5)
    ]

    assert days == [
        "2028-02-29", "2029-02-28", "2030-02-28", "2031-02-28", "2032-02-29",
    ]


def test_a_weekly_reminder_keeps_its_weekday():
    rule = _rule(Recurrence.WEEKLY, count=4)
    anchor = _local(HK, 2026, 8, 8, 9, 0)      # a Saturday

    for i in range(4):
        moment = occurrence_at(anchor=anchor, rule=rule, index=i)
        local = moment.astimezone(ZoneInfo(HK))
        assert local.weekday() == anchor.astimezone(ZoneInfo(HK)).weekday()
        assert local.date().isoformat() == f"2026-08-{8 + 7 * i:02d}"


# ── catch-up ─────────────────────────────────────────────────────────────────


# ── bounds ───────────────────────────────────────────────────────────────────


# ── sub-day recurrence ────────────────────────────────────────────────


def test_the_f1_series_is_one_call_and_eleven_more_firings():
    """The motivating case: a lap update every 10 minutes during a race, which needs a sub-day unit.
    With only calendar units, one `daily` row with `until` two hours out produces exactly ONE firing
    and then ends.

    One call, one series, every occurrence where it was asked for.
    """
    hk = ZoneInfo("Asia/Hong_Kong")
    anchor = datetime(2026, 9, 6, 21, 10, tzinfo=hk).astimezone(UTC)
    rule = RecurrenceRule(
        every=Recurrence.MINUTELY, tz="Asia/Hong_Kong", count=12, interval=10,
        until=datetime(2026, 9, 6, 23, 0, tzinfo=hk).astimezone(UTC),
    )
    fired = [
        occurrence_at(anchor=anchor, rule=rule, index=i).astimezone(hk).strftime("%H:%M")
        for i in range(rule.count)
    ]
    assert fired == [
        "21:10", "21:20", "21:30", "21:40", "21:50", "22:00",
        "22:10", "22:20", "22:30", "22:40", "22:50", "23:00",
    ]


def test_a_sub_day_series_keeps_its_gap_across_a_dst_boundary():
    """The fork that makes `minutely`/`hourly` a different branch from `daily`
    and up, and the reason one `interval` field over one code path would have
    been wrong.

    A calendar rule keeps its LOCAL WALL CLOCK — 「每朝八點」 is 08:00 on both
    sides of a shift, which is the whole argument in `occurrence_at`'s
    docstring. A duration rule must keep its ELAPSED GAP instead: "every hour"
    means 3,600 seconds, and routed through the wall clock it would inherit
    that branch's two resolutions, both wrong here — spring-forward would fire
    an hour LATE, and the autumn overlap would collapse two occurrences into
    one, silently dropping an hour from a series whose entire promise is
    regularity.

    America/New_York springs forward 2026-03-08 02:00, so 01:30 -> 03:30 is a
    real 3,600 seconds even though the labels skip an hour.
    """
    ny = ZoneInfo("America/New_York")
    anchor = datetime(2026, 3, 8, 0, 30, tzinfo=ny).astimezone(UTC)
    rule = RecurrenceRule(
        every=Recurrence.HOURLY, tz="America/New_York", count=5,
    )
    moments = [occurrence_at(anchor=anchor, rule=rule, index=i) for i in range(5)]
    assert [m.astimezone(ny).strftime("%H:%M") for m in moments] == [
        "00:30", "01:30", "03:30", "04:30", "05:30",
    ]
    gaps = {int((b - a).total_seconds()) for a, b in itertools.pairwise(moments)}
    assert gaps == {3600}, "a duration rule must not vary its step"


def test_an_interval_multiplies_a_calendar_unit_too():
    """`weekly x 2` is a fortnight, and it stays on the local wall clock. The
    interval falls out of the same arithmetic for every unit, so refusing it
    above `hourly` would have been an arbitrary hole rather than a decision."""
    hk = ZoneInfo("Asia/Hong_Kong")
    anchor = datetime(2026, 9, 6, 8, 0, tzinfo=hk).astimezone(UTC)
    rule = RecurrenceRule(
        every=Recurrence.WEEKLY, tz="Asia/Hong_Kong", count=3, interval=2,
    )
    dates = [
        occurrence_at(anchor=anchor, rule=rule, index=i).astimezone(hk).date().isoformat()
        for i in range(3)
    ]
    assert dates == ["2026-09-06", "2026-09-20", "2026-10-04"]


def test_the_finest_expressible_recurrence_sits_exactly_on_the_structural_floor():
    """`MIN_PERIOD_SECONDS` cannot fire today, and this is what keeps that
    honest rather than leaving an unreachable check in the file.

    The finest rule the enum can express is `minutely x 1` = 60s, which is
    exactly the floor, so nothing currently trips it. That is a property worth
    pinning in BOTH directions: it says there is no gap between the finest unit
    and the heartbeat tick, and it means the day somebody adds a finer unit
    (`secondly`, or an interval below 1) the floor starts refusing immediately
    instead of being discovered later as decoration.
    """
    finest = RecurrenceRule(
        every=Recurrence.MINUTELY, tz="Asia/Hong_Kong", count=2, interval=1,
    )
    assert finest.period_seconds == MIN_PERIOD_SECONDS


def test_a_calendar_rule_has_no_period_and_says_so():
    """None, never a number. A day is not 86,400 seconds across a DST boundary
    and a month is not any fixed count of them — which is exactly why those
    units walk the calendar. A caller that read None as 0 would compute a floor
    of zero and admit anything."""
    for unit in (Recurrence.DAILY, Recurrence.WEEKLY,
                 Recurrence.MONTHLY, Recurrence.YEARLY):
        rule = RecurrenceRule(every=unit, tz="Asia/Hong_Kong", count=2)
        assert rule.period_seconds is None, unit


def test_an_interval_below_one_is_refused_by_the_type():
    """`interval=0` makes `occurrence_at` return the same instant forever, and
    the structural floor cannot catch it on a CALENDAR rule — those have no
    `period_seconds` for it to compare, so the type carries it."""
    for bad in (0, -1):
        with pytest.raises(ValueError, match="interval"):
            RecurrenceRule(every=Recurrence.DAILY, tz=HK, count=5, interval=bad)


def test_an_interval_past_the_ceiling_is_refused_rather_than_overflowing():
    """`MAX_INTERVAL`. `occurrence_at` steps from the anchor, so a large enough
    multiplier walks off the representable calendar — `yearly x 10000` raises
    `ValueError: year 12026 is out of range` and `minutely x 10**12` overflows
    `timedelta`. `interval` is a number the MODEL writes."""
    with pytest.raises(ValueError, match="interval"):
        RecurrenceRule(
            every=Recurrence.YEARLY, tz=HK, count=2, interval=MAX_INTERVAL + 1,
        )


def test_every_per_unit_table_covers_every_recurrence():
    """The per-unit table is subscripted BARE, so a table missing a unit would make a sub-day series
    raise KeyError after claiming the row, a crash on a background path nobody watches. This gate
    makes adding a unit fail here instead."""
    repeating = set(Recurrence) - {Recurrence.NONE}
    # UNIT_SECONDS is deliberately PARTIAL — a calendar unit has no fixed
    # period — so it is checked as a subset with the sub-day units required.
    assert set(UNIT_SECONDS) == {Recurrence.MINUTELY, Recurrence.HOURLY} < repeating
