"""An event says only what somebody said of when and where; code keeps, checks and orders it."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from nora.agent.ports import adapt
from nora.agent.room import Room
from nora.agent.toolkit.spec import _spec
from nora.config import CognitionConfig
from nora.memory import ActAuthority, PassScope, ReadingRoom, act_pass
from nora.memory.adapters.graph_row_render import _intention
from nora.memory.adapters.tools.intentions import (
    _REFUSALS,
    _make_graph_commit,
    _repair,
    resolve_operation_handles,
)
from nora.memory.adapters.tools.wake import WAKE_VERB_NAMES, WakeToolSurface
from nora.memory.app.admission import AdmissionService
from nora.memory.app.events import IntentionEvents
from nora.memory.domain.admission import Refusal
from nora.memory.domain.events import Event, EventPlace, SetEvent, parse_event
from nora.memory.domain.intention_operations import parse_intention_operation
from nora.memory.domain.operation_fields import InvalidFieldError
from nora.obs.metrics import Metrics
from tests.infra.test_pass_leftovers import opening
from tests.unit.test_cognitive_graph_admission import PASS

DAY = "2027-03-27"
AT = "2027-03-27T19:00:00+00:00"


@pytest.mark.parametrize(("raw", "field"), [
    ({}, "event"), ("Saturday", "event"), ({"hour": "19:00"}, "event.hour"),
    ({"since": DAY}, "event.since"), ({"since": "Saturday evening"}, "event.since"),
    ({"until": AT}, "event.until"), ({"since": AT, "until": AT}, "event.until"),
    ({"since": AT, "date": DAY}, "event.date"), ({"date": AT}, "event.date"),
    ({"since": AT, "part_of_day": "evening"}, "event.part_of_day"),
    ({"date": DAY, "part_of_day": "teatime"}, "event.part_of_day"),
    ({"places": ["Harbour", " "]}, "event.places"),
    ({"places": [f"Place {n}" for n in range(9)]}, "event.places"),
    ({"places": ["Harbour"], "created_by": ""}, "event.created_by"),
    # Nobody can count past the last day there is, in any zone.
    ({"date": "9999-12-31"}, "event.date"), ({"date": "0001-01-01"}, "event.date"),
    ({"since": "9999-12-31T23:00:00-05:00"}, "event.since"),
    ({"since": AT, "until": "9999-12-31T23:00:00-05:00"}, "event.until"),
    # A name is one line that shows all it holds.
    *[({"places": [f"Har{hidden}bour"]}, "event.places") for hidden in (
        "\n", "\r", "\t", "\x00", "\x1b", "\u2028", "\u2029", "\u202e", "\u2066", "\u200f",
        "\u200b", "\U000e0041")],
    ({"places": ["Harbour\n"]}, "event.places"),
])
def test_what_cannot_stand_is_refused_by_the_field_to_repair(raw: Any, field: str) -> None:
    with pytest.raises(InvalidFieldError, match=f"^{field}$"):
        parse_event(raw)
    told = _repair(Refusal("invalid_field", field), {"op": "open"}, claim=False, events=True)
    assert told != _REFUSALS["invalid_field"]


def test_a_name_in_any_script_is_taken_as_it_was_said() -> None:
    names = ["Harbour Lane 12", "海旁\u3000茶餐廳", "کتاب\u200cخانه", "👩\u200d🍳 Ada's", "Café Ü"]
    event = parse_event({"places": names}).event
    assert event is not None and [place.name for place in event.places] == names


@pytest.mark.parametrize("name", [
    "Home", "home 🏠", "HOME 2", "My home", "屋企", "我家", "家", "うち", "집", "Casa", "la maison",
    "Zuhause", "дома", "σπίτι", "البيت", "בית", "घर", "বাড়ি", "บ้าน", "Nhà", "rumah", "ev",
])
def test_a_bare_word_for_home_says_nobodys(name: str) -> None:
    assert EventPlace(name).is_nobodys_home


@pytest.mark.parametrize("name", ["Theo's home", "Theo 屋企", "Casa Lola", "Harbour Lane", "2"])
def test_a_home_with_whose_it_is_and_any_other_name_say_which(name: str) -> None:
    assert not EventPlace(name).is_nobodys_home


@pytest.mark.parametrize("held", [
    {"date": "9999-12-31", "zone": "UTC"}, {"date": DAY, "zone": "Nowhere/Known"},
    {"since": "9999-12-31T23:00:00-05:00"},
])
def test_a_stored_event_without_a_place_in_time_says_so(held: dict) -> None:
    event = Event.from_json(held)
    assert event is not None
    with pytest.raises(ValueError, match="placed in time"):
        event.span()


@pytest.mark.parametrize("held", [
    "Saturday", {"date": 7}, {"date": "Saturday"}, {"since": "2027-03-27T19:00:00"},
    {"places": [{"circle": "circle-1"}]}, {"places": ["Harbour"]},
])
def test_a_stored_event_nobody_can_read_raises_one_error(held: object) -> None:
    with pytest.raises(ValueError):
        Event.from_json(held)


def test_a_day_with_no_hour_gets_none_from_the_tool_or_the_store() -> None:
    raw = resolve_operation_handles({"op": "open", "event": {"since": DAY, "until": DAY}})
    assert raw["event"] == {"since": DAY, "until": DAY}  # type: ignore[index]
    said = parse_event({"date": DAY, "part_of_day": "evening"}).event
    assert said is not None and (said.since, said.until, said.day) == (
        None, None, date(2027, 3, 27))
    held = json.loads(json.dumps(replace(said, zone="UTC").to_json()))
    assert held == {"date": DAY, "zone": "UTC", "part_of_day": "evening"}
    assert Event.from_json(held) == replace(said, zone="UTC")


def test_a_day_is_as_long_as_the_clocks_make_it() -> None:
    spring = Event(day=date(2027, 3, 28), zone="Europe/London")
    autumn = Event(day=date(2027, 10, 31), zone="Europe/London")
    hours = [(ends.astimezone(UTC) - begins.astimezone(UTC)).total_seconds() / 3600
             for begins, ends in (spring.span(), autumn.span())]  # type: ignore[misc]
    assert hours == [23, 25]
    # Its last hour is 23:00 to midnight in summer time, an hour earlier by UTC.
    assert spring.lies_in(datetime(2027, 3, 28, 22, 59, tzinfo=UTC), None)
    assert not spring.lies_in(datetime(2027, 3, 28, 23, 0, tzinfo=UTC), None)


def test_an_instant_keeps_its_own_offset_across_a_change_of_clocks() -> None:
    raw = {"since": "2027-03-28T00:30:00+00:00", "until": "2027-03-28T03:30:00+01:00"}
    event = parse_event(raw).event
    assert event is not None and event.to_json() == raw
    begins, ends = event.span()  # type: ignore[misc]
    assert (ends - begins).total_seconds() == 2 * 3600


def test_an_event_is_coming_until_it_ends_or_begins_without_a_known_end() -> None:
    begins, ends = datetime(2027, 3, 27, 19, tzinfo=UTC), datetime(2027, 3, 27, 22, tzinfo=UTC)
    between = datetime(2027, 3, 27, 20, tzinfo=UTC)
    assert Event(since=begins, until=ends).lies_in(between, None)
    assert not Event(since=begins, until=ends).lies_in(ends, None)
    assert Event(since=begins).lies_in(begins, None)
    assert not Event(since=begins).lies_in(between, None)
    assert not Event(since=begins).lies_in(None, begins)
    assert not Event(places=(EventPlace("Harbour"),)).lies_in(None, None)


def test_an_event_is_taken_only_where_events_are() -> None:
    raw = opening(event={"date": DAY})
    assert parse_intention_operation(raw, PASS) == Refusal("invalid_field", "event")
    taken = parse_intention_operation(raw, PASS, events=True)
    assert taken.event == SetEvent(Event(day=date(2027, 3, 27)))  # type: ignore[union-attr]
    kept = parse_intention_operation(opening(), PASS, events=True)
    dropped = parse_intention_operation(opening(event=None), PASS, events=True)
    assert (kept.event, dropped.event) == (None, SetEvent(None))  # type: ignore[union-attr]


def _admission(*, on: bool) -> AdmissionService:
    identity: Any = SimpleNamespace()
    events = IntentionEvents(identity, SimpleNamespace() if on else None, timezone="UTC")  # type: ignore[arg-type]
    return AdmissionService(
        SimpleNamespace(), identity, SimpleNamespace(), content_checks=True,  # type: ignore[arg-type]
        room_slots=SimpleNamespace(), events=events)  # type: ignore[arg-type]


def _engagement(*, on: bool) -> Any:
    return _make_graph_commit(SimpleNamespace(
        intention_admission=_admission(on=on), metrics=Metrics()))


def _wake(*, on: bool) -> Any:
    surface = WakeToolSurface(
        _admission(on=on), None, lambda platform, id_: Room(  # type: ignore[arg-type]
            platform=platform, conversation_id=id_, roster_source=None),
        Metrics(), content_checks=False, offered=WAKE_VERB_NAMES, allowed_operations=())
    [tool] = [tool for tool in surface.bind(
        PassScope(ReadingRoom("signal", "fixture"), "unit"), datetime(2027, 3, 1, tzinfo=UTC),
        lambda: None) if tool.tool_name == "graph_commit"]
    return tool._tool_func


def _tool(*, on: bool) -> dict:
    return adapt(_spec("graph_commit", _engagement(on=on))).tool_spec


@pytest.mark.parametrize(("make", "occasion"), [(_engagement, "called"), (_wake, "wake")])
@pytest.mark.parametrize("event", [
    {"date": DAY}, {"since": "Saturday"}, {"places": ["Pier"], "created_by": "ana"}, {}, None, "x"])
async def test_an_event_nobody_offered_is_refused_as_any_unknown_field(
    make: Any, occasion: Any, event: Any,
) -> None:
    context = replace(PASS, occasion=occasion)
    with act_pass(ActAuthority(PASS.unit, pass_context=context), shown=frozenset()):
        off = await make(on=False)([opening(event=event)])
        assert off == {
            "status": "refused",
            "operations": [{
                "status": "refused", "reason": "invalid_field", "field": "event",
                "note": "Fix the named field and submit that operation again.",
            }],
            "note": "Use the operation results to repair individual refusals.",
        }
        # The control: where events are offered, a bad one gets a note of its own.
        on = await make(on=True)([opening(event={"since": "Saturday"})])
    [refused] = on["operations"]
    assert (refused["field"], refused["note"]) == (
        "event.since", "Write since as a time with its hour. When no hour was said, give date.")


@pytest.mark.parametrize(("reason", "field", "says"), [
    ("illegal_endpoints", "event", "Put the event on the intention this one serves"),
    ("illegal_transition", "event.created_by", "Who asked for the event stays who it was"),
    ("unresolved_identity", "event.created_by", "For created_by use the identity ID or a shown"),
    ("missing_evidence", "event", "Cite the message that says when or where"),
])
def test_each_refusal_of_an_event_has_a_note_of_its_own(reason: Any, field: str, says: str) -> None:
    refusal, raw = Refusal(reason, field), opening(event={"date": DAY})
    assert _repair(refusal, raw, claim=False, events=True).startswith(says)
    assert _repair(refusal, raw, claim=False) == _REFUSALS[reason]


def test_the_tool_says_where_an_event_goes_and_which_ids_it_takes() -> None:
    told = json.dumps(_tool(on=True)["inputSchema"])
    assert "A reminder of the event is a step that serves this one and carries no event." in told
    assert "created_by, an identity ID or a shown person's entity handle or full ID," in told


def test_the_tool_speaks_of_events_only_while_they_are_on() -> None:
    assert CognitionConfig().intention_events is False
    off, on = _tool(on=False), _tool(on=True)
    without = adapt(_spec("graph_commit", _make_graph_commit(SimpleNamespace(
        intention_admission=None, metrics=Metrics())))).tool_spec
    assert off == without and "part_of_day" not in json.dumps(off)
    assert "part_of_day" in json.dumps(on)
    assert {key: value for key, value in on.items() if key != "inputSchema"} == {
        key: value for key, value in off.items() if key != "inputSchema"}


def _shown(**close_when: object) -> str:
    row: Any = SimpleNamespace(state="open", content="Plan the dinner", occurrence_delivery=None,
                               close_when={"deadline": AT, **close_when})
    return _intention(row, datetime(2027, 3, 20, tzinfo=UTC), due=False)


def test_an_intention_reads_as_before_without_an_event_and_says_what_nobody_said() -> None:
    assert _shown() == _shown(event=None) and "Takes place" not in _shown()
    event = {"date": DAY, "zone": "UTC", "part_of_day": "evening", "created_by": "ana",
             "places": [{"name": "Harbour", "circle": "circle-1", "place": "place-1"},
                        {"name": "Peak"}]}
    line = _shown(event=event)
    assert line.replace(
        " Takes place on Sat 2027-03-27, evening, no hour said at “Harbour” or “Peak” as ana "
        "asked.", "") == _shown()
    assert "circle-1" not in line and "place-1" not in line
