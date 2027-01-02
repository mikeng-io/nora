"""What a model may leave out or write its own way when it opens a reminder, and what it may not."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from nora.agent.ports import adapt
from nora.agent.toolkit.spec import _spec
from nora.domain.time_text import read_time
from nora.memory.adapters.tools.intentions import (
    _admitted_note,
    _make_graph_commit,
    _parse_commit,
    _repair,
    resolve_operation_handles,
)
from nora.memory.domain.admission import Refusal, fields
from nora.memory.domain.admission_proposals import CreateIntention, Revise
from nora.memory.domain.time_trigger import missed_field
from nora.obs.metrics import Metrics
from tests.builders import HONG_KONG
from tests.unit.test_cognitive_graph_admission import PASS

_CALLED = replace(PASS, occasion="called")
_NOW = datetime(2026, 10, 1, 12, tzinfo=UTC)
_AT = {"kind": "time", "at": "Fri 2026-10-02T15:00+08:00"}
_SPOKEN = {"kind": "condition", "form": "identity_event", "value": {
    "identity_id": "author", "platform": "signal", "room": "group", "text": "ready"}}


_OWN = {"form": "act_event", "value": {"own_delivery": True}}


def _reminder(*, drop: tuple[str, ...] = (), **changes: object) -> dict:
    raw = {"op": "open", "form": "achieve", "content": "Call the venue.", "owner": "nora",
           "owed_to": "author", "delivery": "choose_moment", "trigger": _AT, **changes}
    return {key: value for key, value in raw.items() if key not in drop}


def _parsed(raw: dict) -> CreateIntention | Refusal:
    [entry] = _parse_commit([resolve_operation_handles(raw, HONG_KONG)], _CALLED, HONG_KONG)
    assert isinstance(entry, (CreateIntention, Refusal))
    return entry


def _opened(raw: dict) -> CreateIntention:
    entry = _parsed(raw)
    assert isinstance(entry, CreateIntention), entry
    return entry


def _note(raw: dict, field: str) -> str:
    return _repair(Refusal("invalid_field", field), raw, claim=False, zone=HONG_KONG)


def test_a_timed_reminder_without_a_condition_is_done_when_sent() -> None:
    condition = _opened(_reminder()).condition
    assert (condition.form, condition.value) == ("act_event", {"own_delivery": True})


@pytest.mark.parametrize("raw", (
    _reminder(trigger=_SPOKEN), _reminder(form="maintain"),
    _reminder(drop=("trigger",), delivery="when_it_comes_up"), _reminder(owner="author"),
    _reminder(trigger=_SPOKEN, owner="author", owed_to="nora"),
), ids=("said", "maintain", "untimed", "somebody-elses-work", "said-and-owed-to-her"))
def test_nothing_else_may_leave_the_condition_out(raw: dict) -> None:
    assert _parsed(raw) == Refusal("invalid_field", "condition")


def test_a_revision_that_leaves_the_condition_out_does_not_make_one_up() -> None:
    raw = resolve_operation_handles(_reminder(op="revise", base="intention:a"), zone=HONG_KONG)
    [entry] = _parse_commit([raw], _CALLED, zone=HONG_KONG)
    assert isinstance(entry, Revise)
    assert isinstance(entry.replacement, CreateIntention) and entry.replacement.condition is None


def test_a_time_to_act_at_chooses_the_moment_when_no_delivery_is_given() -> None:
    assert _opened(_reminder(drop=("delivery",))).delivery_mode == "choose_moment"


@pytest.mark.parametrize("trigger", (_AT, _SPOKEN), ids=("time", "said"))
def test_a_trigger_that_contradicts_the_delivery_is_told_how_to_write_each(trigger: dict) -> None:
    raw = _reminder(trigger=trigger, delivery="when_it_comes_up", condition=_OWN)
    assert _parsed(raw) == Refusal("invalid_field", "trigger")
    note = _note(raw, "trigger")
    assert "use choose_moment" in note and "leave trigger out" in note


def test_a_new_timed_reminder_owed_to_nora_is_for_the_person_named_as_its_owner() -> None:
    swapped = _reminder(owner="author", owed_to="nora")
    entry = _opened(swapped)
    assert (entry.owner, entry.owed_to) == ("nora", "author")
    for change in ({"condition": _OWN}, {"op": "revise", "base": "intention:a"}):
        [parsed] = _parse_commit(
            [resolve_operation_handles({**swapped, **change}, HONG_KONG)], _CALLED, HONG_KONG)
        entry = parsed.replacement if isinstance(parsed, Revise) else parsed
        assert isinstance(entry, CreateIntention) and entry.owner == "author"


def test_a_contradiction_is_told_at_once_of_all_else_that_is_missing() -> None:
    raw = _reminder(delivery="when_it_comes_up",
                    trigger={**_AT, "at": "Sat 2026-10-02T15:00+08:00"}, condition={
                        "form": "identity_event",
                        "value": {"identity_id": "author", "platform": "signal", "room": "group"}})
    note = _note(raw, "trigger")
    assert "use choose_moment" in note and "write Fri 2026-10-02" in note
    assert "Add deadline" in note and "leave condition out instead" in note
    untyped = {**raw, "condition": {"form": "untyped", "value": "They answered."}}
    assert _parsed(untyped) == Refusal("invalid_field", "deadline")
    assert "use choose_moment" in _note(untyped, "deadline")
    badly_written = _note({**untyped, "deadline": "soon"}, "deadline")
    assert "Write the time as an ISO 8601" in badly_written and "choose_moment" in badly_written
    repaired = {key: value for key, value in raw.items() if key != "condition"}
    assert _opened({**repaired, "delivery": "choose_moment", "trigger": _AT}).owed_to == "author"


def test_a_time_that_has_passed_is_not_answered_with_another_of_her_own() -> None:
    note = _note(_reminder(trigger={**_AT, "at": "2020-10-02T15:00+08:00"}), "trigger.at")
    assert "Do not choose another day or year" in note and "ask when they want it" in note


def test_a_date_that_is_not_its_weekday_is_refused_with_that_date_named_first() -> None:
    raw = _reminder(trigger={**_AT, "at": "Mon 2026-10-04T15:00+08:00"})
    assert _parsed(raw) == Refusal("invalid_field", "trigger.at")
    note = _note(raw, "trigger.at")
    assert "2026-10-04 is a Sunday" in note
    assert (note.index("write Sun 2026-10-04") < note.index("Mon 2026-09-28")
            < note.index("Mon 2026-10-05"))


@pytest.mark.parametrize("text", ("Mon 2026-10-05T15:00+08:00", "2026-10-05 Monday 15:00",
                                  "2026-10-05T15:00+08:00"))
def test_a_time_with_its_own_weekday_or_none_is_read(text: str) -> None:
    assert read_time(text, zone=HONG_KONG) == datetime(2026, 10, 5, 7, tzinfo=UTC)


def test_a_time_without_an_offset_is_of_the_zone_that_is_handed_in() -> None:
    lisbon = ZoneInfo("Europe/Lisbon")
    read = resolve_operation_handles({"kind": "time", "at": "2026-07-01 09:00"}, lisbon)
    assert read == {"kind": "time", "at": "2026-07-01T09:00:00+01:00", "zone": "Europe/Lisbon"}


def test_the_weekday_of_an_end_or_a_deadline_is_only_read_past() -> None:
    entry = _opened(_reminder(deadline="Mon 2026-12-27T08:00+08:00", trigger={
        **_AT, "recurrence": {"every": "weekly", "until": "Mon 2026-12-27T08:00+08:00"}}))
    assert entry.deadline == datetime(2026, 12, 27, tzinfo=UTC)
    assert entry.trigger["recurrence"]["until"] == "2026-12-27T08:00:00+08:00"


def test_a_refused_series_is_told_of_its_missing_end_in_the_same_answer() -> None:
    raw = _reminder(trigger={"kind": "time", "at": "Mon 08:00", "recurrence": {"every": "weekly"}})
    note = _note(raw, "trigger.at")
    assert "ISO 8601" in note and "until" in note and "count" in note


def test_a_refused_series_is_told_of_its_condition_and_its_end_in_the_same_answer() -> None:
    awaited = {"form": "identity_event", "value": _SPOKEN["value"]}
    backwards = {**_AT, "recurrence": {"every": "daily", "until": "2026-01-08"}}
    for trigger, field, end in (
        ({**_AT, "recurrence": {"every": "daily"}}, "trigger.recurrence.count", "Take a year"),
        (backwards, "trigger.recurrence.until", "January 8 after that is in 2027"),
        (backwards, "condition", "2026-01-08, comes before the series starts on 2026-10-02"),
    ):
        note = _note(_reminder(trigger=trigger, condition=awaited), field)
        assert "leave condition out" in note and end in note
    held = _reminder(op="revise", trigger=backwards, condition=awaited)
    assert "own_delivery true" in _note(held, "condition")
    assert "leave condition out" not in _note(held, "condition")


@pytest.mark.parametrize(("at", "recurrence", "field"), (
    (_NOW - timedelta(hours=1), None, "trigger.at"),
    (_NOW - timedelta(minutes=1), None, None),  # the minute she read, a moment ago
    (_NOW + timedelta(hours=1), None, None),
    (_NOW - timedelta(hours=1), {"every": "daily", "count": 3}, "trigger.at"),
    (_NOW + timedelta(days=1), {"every": "daily", "until": _NOW.isoformat()},
     "trigger.recurrence.until"),
), ids=("past", "this-minute", "ahead", "series-from-the-past", "ends-before-it-starts"))
def test_a_time_trigger_that_would_come_late_or_never_names_its_leaf(at, recurrence, field) -> None:
    trigger = {"kind": "time", "at": at.isoformat(), "zone": "UTC",
               **({"recurrence": recurrence} if recurrence else {})}
    assert missed_field(trigger, _NOW) == field


def test_an_admitted_intention_says_the_next_day_it_comes_due_or_that_it_has_none() -> None:
    once = _opened(_reminder())
    stored = fields(once).trigger
    assert "once, on Friday 2026-10-02 at 15:00 (Asia/Hong_Kong)" in _admitted_note(
        once, _NOW, stored)
    assert _admitted_note(once, _NOW + timedelta(days=9), stored).endswith("It is due now.")
    weekly = _opened(_reminder(trigger={
        **_AT, "recurrence": {"every": "weekly", "until": "2026-12-31"}}))
    ahead, due, late, last = (
        _admitted_note(weekly, _NOW + timedelta(days=days), fields(weekly).trigger)
        for days in (0, 2, 80, 99))
    assert "first on Friday 2026-10-02 at 15:00 (Asia/Hong_Kong)" in ahead
    assert "weekly until Thursday 2026-12-31" in ahead
    assert "due now, and next on Friday 2026-10-09 at 15:00" in due
    assert "due now, 12 times, and next on Friday 2026-12-25" in late and "last time" in late
    assert last.endswith("It is due now, 13 times, for the last time.")
    waiting = _opened(_reminder(
        drop=("trigger",), delivery="when_it_comes_up", deadline="2026-12-31",
        condition={"form": "untyped", "value": "The venue answered."}))
    assert "nothing is sent at a set time" in _admitted_note(waiting, _NOW, None)


async def _answer(operations: object) -> dict:
    tool = adapt(_spec("graph_commit", _make_graph_commit(SimpleNamespace(
        intention_admission=None, metrics=Metrics()))))
    use = {"toolUseId": "t", "name": "graph_commit", "input": {"operations": operations}}
    events = [event async for event in tool.stream(use, {})]
    return events[-1]["tool_result"]


async def test_a_list_sent_as_json_text_is_taken_as_that_list() -> None:
    result = await _answer('[{"op": "drop", "base": "intention:a"}]')
    assert "intention store is unavailable" in str(result["content"])  # it reached the tool


async def test_a_list_sent_as_other_text_is_told_what_to_send_instead() -> None:
    result = await _answer("[{'op': 'open', 'condition': {'own_delivery': True}}]")
    assert result["status"] == "error"
    assert "write true, not True" in str(result["content"])
    assert "A new reminder needs no condition" in str(result["content"])


def test_the_time_field_itself_asks_for_the_weekday_and_the_end_for_a_year() -> None:
    tool = adapt(_spec("graph_commit", _make_graph_commit(SimpleNamespace(
        intention_admission=None, metrics=Metrics()))))
    published = tool.tool_spec["inputSchema"]["json"]["$defs"]
    assert "weekday" in published["TimeTriggerInput"]["properties"]["at"]["description"]
    assert "a year" in published["RecurrenceInput"]["properties"]["until"]["description"]
    assert "description" not in published["DeadlineValue"]["properties"]["at"]
