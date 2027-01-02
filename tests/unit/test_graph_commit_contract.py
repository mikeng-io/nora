"""graph_commit publishes only what admission accepts, and a refusal names the leaf to repair."""

from dataclasses import replace
from datetime import datetime, timedelta
from functools import cache, partial
from types import SimpleNamespace
from typing import Any, get_args
from zoneinfo import ZoneInfo

import pytest

from nora.agent.ports import adapt
from nora.agent.toolkit.spec import _spec
from nora.domain.reminders import Recurrence
from nora.domain.ticks import due_tick_of_at
from nora.memory.adapters.query_engine_items import ITEM_FAMILIES
from nora.memory.adapters.tools.intentions import _make_graph_commit, _parse_commit
from nora.memory.adapters.tools.wake import _parse_wake_commit
from nora.memory.app.admission import AdmissionService
from nora.memory.app.events import IntentionEvents
from nora.memory.domain.admission import Admitted, Refusal
from nora.memory.domain.conditions import MATCH_FAMILIES, Comparison, ItemMatch, Op
from nora.memory.domain.intention_operations import ItemMatchValue, RepeatUnit
from nora.memory.domain.time_trigger import decode_time_trigger
from nora.obs.metrics import Metrics
from tests.builders import HONG_KONG
from tests.tool_view import _wake_specs
from tests.unit.test_cognitive_graph_admission import INTENTION, PASS, _one

_WHEN, _LATER = "2099-01-01T00:00:00+00:00", "2099-01-01T01:00:00+00:00"
_MAINTAIN = replace(INTENTION, id="old-maintain", form="maintain")
#: The text a published string field takes, by field name; an unnamed field takes plain text.
_TEXT = {
    "at": _WHEN, "deadline": _WHEN, "review_time": _WHEN, "until": _WHEN, "value": _WHEN,
    "zone": "UTC", "room": "group", "platform": "signal", "rooms": "signal:group",
    "identity_id": "person-a", "owner": "nora", "owed_to": "author", "citations": "item",
    "rests_on": "old-claim", "serves": INTENTION.id, "base": INTENTION.id,
    "target": "old-entity", "path": "state", "since": _WHEN, "date": "2099-01-01",
    "places": "The pier", "created_by": "author",
}
_SCALARS = {"integer": 1, "number": 1.5, "boolean": True, "null": None}
_OWN = {"form": "act_event", "value": {"own_delivery": True}}


@cache
def _surfaces():
    offered: Any = AdmissionService(
        SimpleNamespace(), SimpleNamespace(), SimpleNamespace(),  # type: ignore[arg-type]
        content_checks=False, room_slots=SimpleNamespace(),  # type: ignore[arg-type]
        events=IntentionEvents(SimpleNamespace(), SimpleNamespace(), zone=ZoneInfo("UTC")),
        zone=HONG_KONG)
    with_events = adapt(_spec("graph_commit", _make_graph_commit(SimpleNamespace(
        intention_admission=offered, metrics=Metrics(),
    ))))
    engagement = adapt(_spec("graph_commit", _make_graph_commit(SimpleNamespace(
        intention_admission=None, metrics=Metrics(),
    ))))
    return {
        "wake": (_wake_specs()["graph_commit"]["inputSchema"]["json"], _parse_wake_commit,
                 PASS),
        "engagement": (engagement.tool_spec["inputSchema"]["json"], _parse_commit,
                       replace(PASS, occasion="called")),
        "wake, events on": (_wake_specs(offered)["graph_commit"]["inputSchema"]["json"],
                            partial(_parse_wake_commit, events=True), PASS),
        "engagement, events on": (with_events.tool_spec["inputSchema"]["json"],
                                  partial(_parse_commit, events=True),
                                  replace(PASS, occasion="called")),
    }


def _variants(node: dict, defs: dict, name: str = "") -> list:
    """Every published choice, varied one at a time from the first of each."""
    if "$ref" in node:
        node = defs[node["$ref"].rsplit("/", 1)[1]]
    if "anyOf" in node:
        return [value for branch in node["anyOf"] for value in _variants(branch, defs, name)]
    if "const" in node:
        return [node["const"]]
    if "enum" in node:
        return list(node["enum"])
    kind = node.get("type")
    if kind == "array":
        return [[value] for value in _variants(node["items"], defs, name)]
    if kind != "object":
        return [_TEXT.get(name, "Ask again if the venue does not answer.")
                if kind == "string" else _SCALARS[kind]]
    choices = {key: _variants(sub, defs, key) for key, sub in node["properties"].items()}
    first = {key: values[0] for key, values in choices.items()}
    return [first, *({**first, key: value} for key, values in choices.items()
                     for value in values[1:])]


def _admit(surface: str, raw: dict) -> Admitted | Refusal:
    _, parse, context = _surfaces()[surface]
    [parsed] = parse([raw], context, HONG_KONG)
    if isinstance(parsed, Refusal):
        return parsed
    return _one(replace(parsed, rooms=()) if hasattr(parsed, "rooms") else parsed,
                extra=(_MAINTAIN,), context=context)


#: The tool text: an item match uses its family's own item kind and a field it declares.
_EVENT = {"presence": ("stay_began", "place"), "social": ("post", "network"),
          "watch": ("changed", None)}
_COMPARED = {"equals": "home"}


def _item_match(value: dict) -> dict:
    kind, field = _EVENT[value["family"]]
    where = [{"field": field, "op": entry["op"],
              **({"value": _COMPARED[entry["op"]]} if entry["op"] != "present" else {})}
             for entry in value.get("where", []) if field is not None]
    return {"kind": "condition", "form": "item_match",
            "value": {**value, "kind": kind, "where": where}}


def _published(surface: str) -> list[dict]:
    schema, _, _ = _surfaces()[surface]
    defs = schema["$defs"]
    operations = []
    for branch in schema["properties"]["operations"]["items"]["anyOf"]:
        title = branch["$ref"].rsplit("/", 1)[1]
        if title.startswith(("Drop", "Close", "Entity", "AnswerDeed")):
            continue
        assert defs[title]["additionalProperties"] is False, title
        for raw in _variants(branch, defs):
            if raw["delivery"] == "when_it_comes_up":  # the tool text: no trigger, no rooms
                raw = {key: value for key, value in raw.items() if key not in ("trigger", "rooms")}
            if raw["form"] == "achieve" and raw.get("trigger", {}).get("recurrence"):
                raw = {**raw, "condition": _OWN}  # the tool text: a recurring achieve uses it
            if raw.get("trigger", {}).get("form") == "item_match":
                raw = {**raw, "trigger": _item_match(raw["trigger"]["value"])}
            if raw["op"] == "revise" and raw["form"] == "maintain":
                raw = {**raw, "base": _MAINTAIN.id}
            if (raw.get("event") or {}).get("until"):
                raw = {**raw, "event": {**raw["event"], "until": _LATER}}
            operations.append(raw)
    return operations


@pytest.mark.parametrize("surface", (
    "wake", "engagement", "wake, events on", "engagement, events on"))
def test_every_published_open_and_revise_is_admitted(surface: str) -> None:
    assert any("event" in raw for raw in _published(surface)) is ("events" in surface)
    refused = [(raw, decision) for raw in _published(surface)
               if not isinstance(decision := _admit(surface, raw), Admitted)]
    assert not refused, refused[:3]


def test_a_commit_takes_operations_and_nothing_beside_them() -> None:
    for surface in ("engagement", "engagement, events on"):
        assert set(_surfaces()[surface][0]["properties"]) == {"operations"}, surface


def test_a_published_repeat_unit_is_every_unit_but_none() -> None:
    assert set(get_args(RepeatUnit)) == {unit.value for unit in Recurrence} - {"none"}


_ANSWER = {"identity_id": "person-a", "platform": "signal", "room": "group"}
_SAYS = {"kind": "condition", "form": "identity_event", "value": {**_ANSWER, "text": "ready"}}
_AT = {"kind": "time", "at": _WHEN, "zone": "UTC"}


def _operation(op: str = "open", *, drop: tuple[str, ...] = (), **changes: object) -> dict:
    raw = {
        "op": op, "content": "Ask again if the venue does not answer.", "form": "achieve",
        "condition": {"form": "identity_event", "value": _ANSWER}, "deadline": _WHEN,
        "delivery": "choose_moment", "trigger": _SAYS, "owner": "nora", "owed_to": "author",
        "citations": ["item"], **({"rooms": ["signal:group"]} if op == "open" else
                                  {"base": INTENTION.id}),
    }
    return {key: value for key, value in {**raw, **changes}.items() if key not in drop}


_ARRIVAL = {"family": "presence", "about": "person-a", "kind": "stay_began",
            "where": [{"field": "place", "op": "equals", "value": "home"}]}


def _arrives(**changes: object) -> dict:
    return {"kind": "condition", "form": "item_match", "value": {**_ARRIVAL, **changes}}


def _every(unit: object = "daily", **changes: object) -> dict:
    return {**_AT, "recurrence": {"every": unit, "count": 1, **changes}}


@pytest.mark.parametrize("surface", ("wake", "engagement"))
@pytest.mark.parametrize(("bound", "expected"), [
    ({"until": "2099-01-01T23:00:00+08:00"}, 12),
    ({"until": "2099-01-01T23:00:00+08:00", "count": 11}, 12),
    ({"count": 11}, 11),
], ids=["until-inclusive", "until-overrides-count", "count-only"])
def test_an_admitted_series_uses_its_end_bound(
    surface: str, bound: dict[str, int | str], expected: int,
) -> None:
    start = datetime.fromisoformat("2099-01-01T21:10:00+08:00")
    trigger = {
        **_AT, "at": start.isoformat(), "zone": "Asia/Hong_Kong",
        "recurrence": {"every": "minutely", "interval": 10, **bound},
    }
    admitted = _admit(surface, _operation(condition=_OWN, trigger=trigger))
    assert isinstance(admitted, Admitted)
    schedule = decode_time_trigger(admitted.row.trigger)
    assert schedule is not None
    assert list(schedule.due_occurrences(due_tick_of_at(start + timedelta(hours=2)), 0)) == [
        start + timedelta(minutes=10 * index) for index in range(expected)
    ]


@pytest.mark.parametrize("surface", ("wake", "engagement"))
@pytest.mark.parametrize(("raw", "field"), (
    pytest.param(_operation(rooms=["signal:elsewhere"]), "condition.value.room",
                 id="condition-room-is-not-the-delivery-room"),
    pytest.param(_operation(condition={"form": "identity_event",
                                       "value": {**_ANSWER, "identity_id": " "}}),
                 "condition.value.identity_id", id="blank-awaited-identity"),
    pytest.param(_operation(condition={"form": "predicate", "value": {
        "graph_id": "aggregate", "path": [], "equals": "ready"}}),
                 "condition.value.path", id="empty-predicate-path"),
    pytest.param(_operation(form="maintain", drop_when={"form": "deadline", "value": _WHEN}),
                 "condition.form", id="awaiting-on-a-maintain"),
    pytest.param(_operation(drop_when={"form": "identity_event", "value": _ANSWER}),
                 "drop_when.form", id="awaiting-as-drop-when"),
    pytest.param(_operation(drop_when={"form": "deadline", "value": {"at": "soon"}}),
                 "drop_when.value.at", id="drop-when-without-an-instant"),
    pytest.param(_operation(trigger={**_SAYS, "value": _ANSWER}), "trigger.value.text",
                 id="said-trigger-without-text"),
    pytest.param(_operation(trigger={**_SAYS, "value": {**_ANSWER, "text": "  "}}),
                 "trigger.value.text", id="said-trigger-with-blank-text"),
    pytest.param(_operation(trigger={k: v for k, v in _SAYS.items() if k != "kind"}),
                 "trigger.kind", id="trigger-without-kind"),
    pytest.param(_operation(trigger={"kind": "condition", "form": "deadline",
                                     "value": {"at": _WHEN}}),
                 "trigger.form", id="trigger-with-a-closing-form"),
    pytest.param(_operation(trigger={"kind": "condition", "form": "predicate",
                                     "value": {"graph_id": "aggregate"}}),
                 "trigger.value.path", id="predicate-trigger-without-path"),
    *(pytest.param(_operation(trigger=_arrives(**change)), leaf, id=name)
      for name, change, leaf in (
        ("event-family-outside-the-registry", {"family": "calendar"}, "trigger.value.family"),
        ("event-about-nobody", {"about": " "}, "trigger.value.about"),
        ("event-kind-of-another-family", {"kind": "post"}, "trigger.value.kind"),
        ("event-value-with-an-extra-key", {"room": "group"}, "trigger.value"),
        ("event-field-the-family-lacks", {"where": [{"field": "account", "op": "present"}]},
         "trigger.value.where.0.field"),
        ("event-trip-bounds-no-place", {"kind": "trip_began"}, "trigger.value.where.0.field"),
        ("item-watch-has-no-fields", {"family": "watch", "kind": "changed", "where": [
            {"field": "price", "op": "present"}]}, "trigger.value.where.0.field"),
        ("event-field-compared-twice", {"family": "social", "kind": "post", "where": [
            {"field": "network", "op": "equals", "value": "instagram"},
            {"field": "network", "op": "equals", "value": "x"}]}, "trigger.value.where.1.field"),
        ("event-op-outside-the-set", {"where": [{"field": "place", "op": "near", "value": 1}]},
         "trigger.value.where.0.op"),
        ("event-present-with-a-value", {"where": [
            {"field": "place", "op": "present", "value": "home"}]}, "trigger.value.where.0.value"),
        *((f"event-op-{op}", {"where": [{"field": "place", "op": op, "value": "ho"}]},
           "trigger.value.where.0.op") for op in ("prefix", "contains", "one_of", "at_least")),
        *((f"event-equals-{type(value).__name__}", {"where": [
            {"field": "place", "op": "equals", "value": value}]}, "trigger.value.where.0.value")
          for value in (None, 1, True, 1.5, ["home"], " ")),
    )),
    pytest.param(_operation(condition={"form": "item_match", "value": _ARRIVAL}),
                 "condition.form", id="event-match-is-a-trigger-only"),
    pytest.param(_operation(trigger={**_AT, "at": "soon"}), "trigger.at",
                 id="time-trigger-without-an-instant"),
    pytest.param(_operation(trigger={**_AT, "zone": "Mars/Base"}), "trigger.zone",
                 id="time-trigger-in-an-unknown-zone"),
    pytest.param(_operation(trigger=_every(count=0)), "trigger.recurrence.count",
                 id="recurrence-count-zero"),
    pytest.param(_operation(trigger=_every("none")), "trigger.recurrence.every",
                 id="recurrence-of-none"),
    pytest.param(_operation(trigger=_every(interval=0)), "trigger.recurrence.interval",
                 id="recurrence-interval-zero"),
    pytest.param(_operation(trigger=_every(stop_after_delivery="yes")),
                 "trigger.recurrence.stop_after_delivery", id="stop-after-delivery-not-a-flag"),
    pytest.param(_operation(trigger=_every(stop_after_delivery=True), deadline=_WHEN, condition={
        "form": "untyped", "value": "The game is discounted."}), "condition",
                 id="a-look-that-stops-needs-a-condition-code-can-check"),
    pytest.param(_operation(trigger=_every()), "condition",
                 id="recurring-series-ends-on-an-answer"),
    pytest.param(_operation(trigger=_every(), condition={
        "form": "act_event", "value": {"act_id": "act-1"}}), "condition",
                 id="recurring-series-ends-on-one-named-act"),
    pytest.param(_operation(trigger=_every(), condition={"form": "predicate", "value": {
        "graph_id": "aggregate", "path": ["state"], "equals": "ready"}}), "condition",
                 id="recurring-series-ends-on-a-state"),
    pytest.param(_operation("revise", drop=("content",)), "content",
                 id="revise-without-content"),
    pytest.param(_operation("revise", rooms=["signal:group"]), "rooms", id="revise-with-rooms"),
))
def test_a_refusal_names_the_leaf_to_repair(surface: str, raw: dict, field: str) -> None:
    assert _admit(surface, raw) == Refusal("invalid_field", field)


_UNTYPED = {"form": "untyped", "value": "The room settles the open question."}


@pytest.mark.parametrize("surface", ("wake", "engagement"))
@pytest.mark.parametrize("condition", (_OWN, _UNTYPED), ids=("own-delivery", "untyped"))
def test_a_recurring_achieve_admits_only_conditions_that_cannot_skip_an_occurrence(
    surface: str, condition: dict,
) -> None:
    raw = _operation(trigger=_every(count=3), condition=condition)
    assert isinstance(_admit(surface, raw), Admitted)


def test_the_same_qualified_room_can_be_used_for_destination_condition_and_trigger():
    _, parse, context = _surfaces()["wake"]
    answer = {**_ANSWER, "room": "signal:group"}
    [op] = parse([_operation(
        condition={"form": "identity_event", "value": answer},
        trigger={**_SAYS, "value": {**answer, "text": "ready"}},
        deadline="2099-01-01T00:00+00:00",
    )], context, HONG_KONG)
    assert op.rooms == ("signal:group",)
    assert op.condition.value == _ANSWER
    assert op.trigger == _SAYS


@pytest.mark.parametrize("raw", [{}, {"citations": "c4f1"}, {"citations": [3, None]}])
def test_a_malformed_operation_still_gets_a_refusal_note(raw):
    from nora.memory.adapters.tools.intentions import _repair

    for field in ("target", "citations"):
        note = _repair(Refusal("unrooted_citation", field, "row-1"), raw, claim=False,
                       zone=HONG_KONG)
        assert note == "Cite a graph row grounded in observation or computation."


def test_the_published_match_families_are_the_registry() -> None:
    assert set(get_args(ItemMatchValue.__annotations__["family"])) == set(MATCH_FAMILIES)
    assert set(ITEM_FAMILIES) == set(MATCH_FAMILIES)
    assert set(get_args(Op)) == {"equals", "present"}


def test_every_declared_field_and_kind_has_a_seek() -> None:
    for name, family in MATCH_FAMILIES.items():
        for kind, fields in family.kinds.items():
            where = tuple(Comparison(field, op, "x" if op == "equals" else None)
                          for field in fields for op in get_args(Op))
            condition = ItemMatch(name, "about", kind, where)
            compiled = str(ITEM_FAMILIES[name].keys("unit", condition, "intention"))
            assert compiled.count("IS NOT NULL") >= len(fields), name
