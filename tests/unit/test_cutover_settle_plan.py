"""What the catch-up owes each of production's reminders, and what waits for the operator."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid5

import pytest

from nora.domain.reminders import (
    PROACTIVE_KIND,
    Recurrence,
    RecurrenceRule,
    Reminder,
    ReminderState,
    Series,
    occurrence_at,
)
from nora.memory.domain.cutover_rules import GraphImportError
from nora.memory.domain.cutover_settle import (
    Place,
    SettleQuestion,
    SettleRulings,
    plan_reminders,
    refuse_wrong_rulings,
    require_ruled,
)
from nora.memory.domain.time_trigger import decode_time_trigger

STOP = datetime(2026, 12, 10, 4, 0, tzinfo=UTC)
HERE = Place("unit-a", "room-a")
HOUR = timedelta(hours=1)
SERIES = UUID(int=900)
RULE = RecurrenceRule(Recurrence.DAILY, "Asia/Hong_Kong", 10)
ANCHOR = STOP - 5 * timedelta(days=1) + HOUR
ONE = str(UUID(int=1))


def reminder(number=1, *, due=STOP + HOUR, state="pending", **extra) -> Reminder:
    return Reminder(
        id=UUID(int=number), requester_person_id="person-a", platform="signal",
        conversation_id="room-a", conversation_type="group", text="Generated words",
        created_at=STOP - timedelta(days=9), due_at=due, state=ReminderState(state),
        fired_at=None, outcome=None, **extra,
    )


def daily(index, number=1, *, state="pending", rule=RULE, anchor=ANCHOR) -> Reminder:
    return reminder(
        number, due=occurrence_at(anchor=anchor, rule=rule, index=index), state=state,
        series=Series(SERIES, anchor, index, rule),
    )


def plan(*rows, place=HERE, **due):
    return plan_reminders(
        [(row, place) for row in rows], stop=STOP, rulings=SettleRulings(due=due),
    )


def owed(result) -> list[tuple[str, datetime, object]]:
    return [(o.key, o.reminder.due_at, o.reminder.series) for o in result.owed]


def test_a_reminder_not_yet_due_is_owed_once_from_its_own_row() -> None:
    result = plan(reminder())
    assert owed(result) == [(ONE, STOP + HOUR, None)]
    at = (STOP + HOUR).isoformat()
    assert result.owed[0].trigger == {"kind": "time", "at": at, "zone": "UTC"}
    assert result.questions == ()


def test_a_series_keeps_its_anchor_offset_and_what_remains() -> None:
    [due] = plan(daily(6)).owed
    trigger = decode_time_trigger(due.trigger)
    assert trigger is not None
    assert (trigger.series_anchor, trigger.series_offset) == (ANCHOR, 6)
    assert trigger.recurrence is not None and trigger.recurrence.count == 4
    assert [trigger.occurrence(i) for i in range(5)] == [
        occurrence_at(anchor=ANCHOR, rule=RULE, index=6 + i) for i in range(4)
    ] + [None]


def test_a_monthly_series_comes_back_to_its_anchor_day() -> None:
    monthly = RecurrenceRule(Recurrence.MONTHLY, "UTC", 6)
    anchor = datetime(2026, 1, 31, 9, 0, tzinfo=UTC)
    february = daily(1, rule=monthly, anchor=anchor)
    stop = february.due_at - HOUR
    [due] = plan_reminders([(february, HERE)], stop=stop, rulings=SettleRulings()).owed
    trigger = decode_time_trigger(due.trigger)
    assert trigger is not None
    assert (trigger.occurrence(0), trigger.occurrence(1)) == (
        datetime(2026, 2, 28, 9, 0, tzinfo=UTC), datetime(2026, 3, 31, 9, 0, tzinfo=UTC),
    )


def test_a_due_reminder_waits_for_the_operator() -> None:
    result = plan(daily(4))
    assert result.owed == ()
    assert result.questions == (SettleQuestion("due", ONE),)
    with pytest.raises(GraphImportError) as refused:
        require_ruled(result.questions, SettleRulings())
    assert refused.value.code == "unruled"


def test_a_due_occurrence_ruled_to_send_goes_once_and_its_series_goes_on() -> None:
    row = daily(4)
    result = plan(row, **{ONE: "send"})
    successor = daily(5)
    assert owed(result) == [
        (f"{ONE}/once", row.due_at, None),
        (_successor_id(5), successor.due_at, successor.series),
    ]
    require_ruled(result.questions, SettleRulings(due={ONE: "send"}))


def test_a_due_occurrence_ruled_sent_leaves_only_its_series() -> None:
    result = plan(daily(4), **{ONE: "sent"})
    assert [key for key, _, _ in owed(result)] == [_successor_id(5)]


def test_an_interrupted_send_owes_at_most_itself() -> None:
    firing = daily(4, state="firing")
    assert plan(firing, **{ONE: "sent"}).owed == ()
    assert owed(plan(firing, **{ONE: "send"})) == [(f"{ONE}/once", firing.due_at, None)]
    lone = reminder(due=STOP + HOUR, state="firing")
    assert plan(lone).questions == (SettleQuestion("due", ONE),)


def test_a_closed_or_proactive_row_owes_nothing() -> None:
    idea = reminder(2, kind=PROACTIVE_KIND, payload={})
    result = plan(
        replace(reminder(1), state=ReminderState.DONE), reminder(3, state="cancelled"), idea,
    )
    assert (result.owed, result.questions, result.proactive) == ((), (), 1)


def test_a_room_no_unit_holds_is_listed_and_blocks_the_settle() -> None:
    result = plan(reminder(), place=None)
    assert result.questions == (SettleQuestion("no_room", ONE),)
    with pytest.raises(GraphImportError) as refused:
        require_ruled(result.questions, SettleRulings())
    assert refused.value.details == (f"no_room:{ONE}",)


def test_a_ruling_on_no_listed_case_is_refused() -> None:
    with pytest.raises(GraphImportError) as refused:
        refuse_wrong_rulings((), SettleRulings(due={ONE: "send"}, disputes={"d": ()}))
    assert refused.value.code == "invalid_ruling"
    assert refused.value.details == ("dispute:d", f"due:{ONE}")


def _successor_id(index: int) -> str:
    return str(uuid5(SERIES, str(index)))


def test_the_stop_is_floored_to_its_minute_as_production_reads_its_clock() -> None:
    stop = STOP + timedelta(seconds=10)
    next_minute = reminder(due=STOP + timedelta(minutes=1))
    result = plan_reminders([(next_minute, HERE)], stop=stop, rulings=SettleRulings())
    assert (len(result.owed), result.questions) == (1, ())
    this_minute = reminder(due=STOP - timedelta(seconds=5))
    result = plan_reminders([(this_minute, HERE)], stop=stop, rulings=SettleRulings())
    assert result.questions == (SettleQuestion("due", ONE),)


def test_a_due_ruling_other_than_sent_or_send_is_refused() -> None:
    asked = plan(daily(4)).questions
    with pytest.raises(GraphImportError) as refused:
        refuse_wrong_rulings(asked, SettleRulings(due={ONE: "sned"}))  # type: ignore[dict-item]
    assert refused.value.details == (f"due:{ONE}",)
