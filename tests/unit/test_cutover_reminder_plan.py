"""Which intention stands for each reminder production would still keep."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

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
from nora.memory.domain.cutover_reminder import (
    OpenIntention,
    Place,
    ProductionReminder,
    ReminderQuestion,
    ReminderRulings,
    plan_reminders,
    reminder_trigger,
)
from nora.memory.domain.cutover_rules import GraphImportError
from nora.memory.domain.time_trigger import decode_time_trigger

STOP = datetime(2026, 12, 10, 4, 0, tzinfo=UTC)
HERE, THERE = Place("unit-a", "signal:room-a"), Place("unit-b", "signal:room-b")
HOUR = timedelta(hours=1)
SERIES = UUID(int=900)
RULE = RecurrenceRule(Recurrence.DAILY, "Asia/Hong_Kong", 10)
ANCHOR = STOP - 5 * timedelta(days=1) + HOUR


def reminder(number=1, *, due=STOP + HOUR, state="pending", person="person-a", **extra):
    return Reminder(
        id=UUID(int=number), requester_person_id=person, platform="signal",
        conversation_id="room-a", conversation_type="group", text="Generated words",
        created_at=STOP - timedelta(days=9), due_at=due, state=ReminderState(state),
        fired_at=None, outcome=None, **extra,
    )


def daily(index, number=1, *, state="pending"):
    return reminder(
        number, due=occurrence_at(anchor=ANCHOR, rule=RULE, index=index), state=state,
        series=Series(SERIES, ANCHOR, index, RULE),
    )


def intention(name, row, *, place=HERE, person="person-a", trigger=None):
    return OpenIntention(name, place, person, trigger or reminder_trigger(row))


def plan(rows, intentions=(), *, place=HERE, gone=(), **rulings):
    return plan_reminders(
        [r if isinstance(r, ProductionReminder) else ProductionReminder(r, place) for r in rows],
        intentions, withdrawn=gone, stop=STOP, rulings=ReminderRulings(**rulings),
    )


def kept(result):
    return [(str(k.reminder.id), k.intention) for k in result.kept]


ONE, TWO = str(UUID(int=1)), str(UUID(int=2))


def test_a_matching_intention_is_kept_and_a_missing_one_is_created():
    result = plan([reminder(1), reminder(2, due=STOP + 3 * HOUR)], [intention("i", reminder(1))])
    assert kept(result) == [(ONE, "i"), (TWO, None)]
    assert result.silenced == result.ended == result.questions == ()


@pytest.mark.parametrize("other", [
    intention("i", reminder(due=STOP + 2 * HOUR)),
    intention("i", reminder(), place=THERE),
    intention("i", reminder(), person="person-b"),
    intention("i", daily(5)),
    intention("i", reminder(), trigger={"kind": "condition"}),
])
def test_an_intention_no_promise_stands_behind_is_silenced(other):
    result = plan([reminder()], [other])
    assert kept(result) == [(ONE, None)]
    assert result.silenced == (other,)


def test_the_same_minute_is_enough():
    due = STOP + HOUR
    result = plan([reminder(due=due)], [intention("i", reminder(due=due - timedelta(seconds=20)))])
    assert kept(result) == [(ONE, "i")]


def test_a_series_starts_at_its_next_occurrence_with_what_remains():
    result = plan([daily(4, 2, state="done"), daily(5)], [intention("i", daily(0, 9))])
    [only] = result.kept
    schedule = decode_time_trigger(only.trigger)
    assert (only.intention, schedule.at) == ("i", daily(5).due_at)
    assert [schedule.occurrence(n) for n in (1, 4, 5)] == [
        daily(6).due_at, daily(9).due_at, None,
    ]
    assert result.ended == ()


@pytest.mark.parametrize(("state", "ending"), [
    ("done", "achieved"), ("cancelled", "dropped"), ("failed", "leaked"),
])
def test_an_ended_reminder_ends_its_intention_when_production_did(state, ending):
    row = replace(reminder(due=STOP - HOUR, state=state), fired_at=STOP - HOUR / 2)
    result = plan([row], [intention("i", row)])
    [only] = result.ended
    assert (only.intention, only.ending, only.at) == ("i", ending, STOP - HOUR / 2)
    assert result.kept == result.silenced == ()


def test_an_intention_an_ended_promise_also_matches_is_asked_about():
    """A changed reminder is a cancelled one and a new one: the schedule can't say whose words."""
    rows = [reminder(1, state="cancelled"), reminder(2)]
    held = [intention("i", reminder())]
    result = plan(rows, held)
    assert (result.unruled, result.kept, result.ended) == (
        (ReminderQuestion("shared", TWO),), (), (),
    )
    assert [i.id for i in result.silenced] == ["i"]
    assert kept(plan(rows, held, shared={TWO: "take"})) == [(TWO, "i")]
    result = plan(rows, held, shared={TWO: "new"})
    assert kept(result) == [(TWO, None)]
    assert [(e.intention, e.ending) for e in result.ended] == [("i", "dropped")]


def test_two_promises_in_one_minute_wait_to_be_told_apart():
    rows, held = [reminder(1), reminder(2)], [intention("i", reminder())]
    result = plan(rows, held)
    assert result.unruled == (ReminderQuestion("shared", ONE), ReminderQuestion("shared", TWO))
    assert result.kept == ()
    assert kept(plan(rows, held, shared={ONE: "new", TWO: "take"})) == [(ONE, None), (TWO, "i")]
    with pytest.raises(GraphImportError):
        plan(rows, held, shared={ONE: "take", TWO: "take"})


def test_questions_after_a_due_ruling_name_production_s_reminder():
    held = [intention("i", daily(0, 9)), intention("j", daily(0, 8))]
    result = plan([daily(2)], held, due={ONE: "send"})
    assert result.unruled == (ReminderQuestion("several", ONE),)
    result = plan([daily(2)], gone=[intention("i", daily(0, 9))], due={ONE: "send"})
    assert result.unruled == (ReminderQuestion("withdrawn", ONE),)


def test_several_matches_wait_for_a_choice_and_say_nothing_until_then():
    both = [intention("i", reminder()), intention("j", reminder())]
    question = ReminderQuestion("several", ONE)
    result = plan([reminder()], both)
    assert result.unruled == (question,)
    assert result.kept == ()
    assert result.silenced == tuple(both)
    result = plan([reminder()], both, chosen={ONE: "j"})
    assert (kept(result), result.unruled) == ([(ONE, "j")], ())
    assert result.silenced == (both[0],)


def test_one_due_by_the_stop_waits_for_a_ruling():
    row = reminder(due=STOP)
    result = plan([row], [intention("i", row)])
    assert result.unruled == (ReminderQuestion("due", ONE),)
    assert result.kept == result.ended == ()
    assert [i.id for i in result.silenced] == ["i"]
    result = plan([row], [intention("i", row)], due={ONE: "send"})
    assert (kept(result), result.unruled) == ([(ONE, "i")], ())
    result = plan([row], [intention("i", row)], due={ONE: "sent"})
    assert [(e.intention, e.ending, e.at) for e in result.ended] == [("i", "achieved", STOP)]


def test_a_series_due_by_the_stop_goes_on_after_what_was_sent():
    result = plan([daily(4)], [intention("i", daily(0, 9))], due={ONE: "sent"})
    [only] = result.kept
    assert (only.intention, only.reminder.due_at) == ("i", daily(5).due_at)
    result = plan([daily(4)], [intention("i", daily(0, 9))], due={ONE: "send"})
    assert [(k.intention, k.reminder.due_at) for k in result.kept] == [
        ("i", daily(5).due_at), (None, daily(4).due_at),
    ]
    assert "recurrence" not in result.kept[1].trigger


def test_a_series_several_occurrences_late_is_sent_once_and_goes_on():
    """Production claims an overdue row once and resumes after now, so the release does too."""
    result = plan([daily(2)], [intention("i", daily(0, 9))], due={ONE: "send"})
    [series, once] = result.kept
    assert (series.intention, series.reminder.due_at) == ("i", daily(5).due_at)
    assert (once.intention, once.reminder.due_at, once.reminder.series) == (
        None, daily(2).due_at, None,
    )
    trigger = decode_time_trigger(series.trigger)
    assert trigger is not None
    assert trigger.at == daily(5).due_at


def test_an_interrupted_last_occurrence_ends_nothing_before_the_ruling():
    rows = [daily(8, 2, state="done"), daily(9, 1, state="firing")]
    result = plan(rows, [intention("i", daily(0, 9))])
    assert result.unruled == (ReminderQuestion("due", ONE),)
    assert result.ended == ()
    result = plan(rows, [intention("i", daily(0, 9))], due={ONE: "sent"})
    assert [(e.intention, e.ending) for e in result.ended] == [("i", "achieved")]
    result = plan(rows, [intention("i", daily(0, 9))], due={ONE: "send"})
    assert kept(result) == [(ONE, "i")]


def test_an_interrupted_occurrence_is_settled_apart_from_its_series():
    rows = [daily(4, 1, state="firing"), daily(5, 2)]
    held = [intention("i", daily(0, 9))]
    for verdict in ({}, {"due": {ONE: "sent"}}):
        assert kept(plan(rows, held, **verdict)) == [(TWO, "i")]
    result = plan(rows, held, due={ONE: "send"})
    assert kept(result) == [(ONE, None), (TWO, "i")]
    assert "recurrence" not in result.kept[0].trigger


def test_an_interrupted_one_is_asked_about_whatever_its_time():
    row = reminder(state="firing")
    result = plan([row], [intention("i", row)])
    assert (result.unruled, result.kept) == ((ReminderQuestion("due", ONE),), ())


def test_an_open_series_is_not_ended_by_its_earlier_occurrences():
    result = plan([daily(3, 2, state="done"), daily(4)], [intention("i", daily(0, 9))])
    assert result.unruled == (ReminderQuestion("due", ONE),)
    assert result.ended == ()
    assert [i.id for i in result.silenced] == ["i"]


@pytest.mark.parametrize(("ruling", "made"), [({}, []), ({ONE: "drop"}, []), (
    {ONE: "keep"}, [(ONE, None)],
)])
def test_a_promise_whose_words_were_withdrawn_is_made_again_only_when_ruled_so(ruling, made):
    gone = [intention("i", reminder())]
    result = plan([reminder()], gone=gone, withdrawn=ruling)
    question = ReminderQuestion("withdrawn", ONE)
    assert kept(result) == made
    assert result.questions == (question,)
    assert result.unruled == (() if ruling else (question,))
    assert kept(plan([reminder()], [intention("j", reminder())], gone=gone)) == [(ONE, "j")]


def test_a_proactive_idea_is_counted_and_a_room_without_a_unit_is_listed():
    result = plan([
        reminder(1, kind=PROACTIVE_KIND), ProductionReminder(reminder(2), None),
    ])
    assert (result.proactive, result.kept) == (1, ())
    assert result.unruled == (ReminderQuestion("no_room", TWO),)


@pytest.mark.parametrize("rulings", [
    {"due": {ONE: "sent"}}, {"chosen": {ONE: "i"}}, {"due": {TWO: "send"}},
    {"withdrawn": {ONE: "keep"}},
])
def test_a_ruling_that_answers_no_question_is_refused(rulings):
    with pytest.raises(GraphImportError) as refused:
        plan([replace(reminder())], [intention("i", reminder())], **rulings)
    assert refused.value.code == "invalid_ruling"
