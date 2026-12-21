"""Witness references and truth values shared by observe and verify."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, cast, get_args

Truth = Literal["true", "false", "unknown"]
Ending = Literal["achieved", "dropped", "ceased"]
Scalar = str | int | float | bool | None


@dataclass(frozen=True, slots=True)
class ActEvent:
    act_id: str


@dataclass(frozen=True, slots=True)
class OwnDelivery:
    """The intention's latest authorised delivery."""


@dataclass(frozen=True, slots=True)
class IdentityEvent:
    identity_id: str
    platform: str
    room: str
    text: str | None = None


@dataclass(frozen=True, slots=True)
class Predicate:
    graph_id: str
    path: tuple[str, ...]
    equals: Scalar

    def measure(self, value: Mapping[str, object]) -> Truth:
        field: object = value
        for key in self.path:
            if not isinstance(field, Mapping) or key not in field:
                return "unknown"
            field = field[key]
        if field is not None and type(field) not in (bool, str, int, float):
            return "unknown"
        if isinstance(field, bool) != isinstance(self.equals, bool):
            return "false"
        return "true" if field == self.equals else "false"


#: Deterministic comparisons only: what needs reading for meaning belongs to a pass.
Op = Literal["equals", "one_of", "at_least", "at_most", "present"]


@dataclass(frozen=True, slots=True)
class EventFamily:
    """What one item family offers a trigger: its fields and kinds, None for any."""

    #: None: any dotted path into the item's record, checked in shape only.
    fields: frozenset[str] | None
    kinds: frozenset[str] | None = None
    #: Its items are location rows: a trigger on it delivers only where location is on.
    location: bool = False


#: The closed registry of item families an event match reads. A new source is one entry here.
EVENT_FAMILIES: Mapping[str, EventFamily] = {
    "presence": EventFamily(
        frozenset({"place"}),
        frozenset({"stay_began", "stay_ended", "trip_began", "trip_ended"}), location=True,
    ),
    "social": EventFamily(
        frozenset({"network", "account", "caption"}),
        frozenset({"story_frame", "post", "reel", "thread_post"}),
    ),
    "watch": EventFamily(None),
}
_PATH = re.compile(r"[^.\s]+(?:\.[^.\s]+)*")


def declares(family: EventFamily, field: str) -> bool:
    if family.fields is None:
        return _PATH.fullmatch(field) is not None
    return field in family.fields


def _number(value: object) -> bool:
    return type(value) in (int, float)


@dataclass(frozen=True, slots=True)
class Comparison:
    field: str
    op: Op
    value: Scalar | tuple[Scalar, ...] = None

    def holds(self, fields: Mapping[str, Scalar]) -> bool:
        """A missing field fails every comparison but `present` alike: it never matches."""
        if self.field not in fields or fields[self.field] is None:
            return False
        found = fields[self.field]
        if self.op == "present":
            return True
        if self.op == "equals":
            return isinstance(found, bool) == isinstance(self.value, bool) and found == self.value
        if self.op == "one_of":
            return isinstance(self.value, tuple) and any(
                Comparison(self.field, "equals", option).holds(fields) for option in self.value)
        if not (_number(found) and _number(self.value)):
            return False
        return found >= self.value if self.op == "at_least" else found <= self.value  # type: ignore[operator]


@dataclass(frozen=True, slots=True)
class EventMatch:
    family: str
    about: str
    kind: str
    where: tuple[Comparison, ...] = ()

    def matches(self, fields: Mapping[str, Scalar]) -> bool:
        return all(comparison.holds(fields) for comparison in self.where)


ConditionValue = ActEvent | OwnDelivery | IdentityEvent | Predicate | EventMatch


def _scalar(value: object) -> bool:
    """A value a comparison can hold: a missing field never matches, so null is never one."""
    return type(value) in (bool, str, int, float)


def _comparison(raw: object) -> tuple[Comparison | None, str]:
    """Decode one `where` entry, or name its leaf that does not."""
    if not isinstance(raw, Mapping) or set(raw) - {"field", "op", "value"}:
        return None, ""
    op, value = raw.get("op"), raw.get("value")
    if not isinstance(op, str) or op not in get_args(Op):
        return None, ".op"
    if op == "one_of" and isinstance(value, list) and value and all(map(_scalar, value)):
        return Comparison(str(raw.get("field")), "one_of", tuple(value)), ""
    valid = {
        "present": "value" not in raw,
        "at_least": _number(value),
        "at_most": _number(value),
        "equals": _scalar(value),
    }.get(op, False)
    if not valid:
        return None, ".value"
    return Comparison(str(raw.get("field")), cast(Op, op), cast(Scalar, value)), ""


def _event_match(value: Mapping[str, object]) -> tuple[EventMatch | None, str]:
    """Decode an event match, or name the leaf under `value` that keeps it from decoding."""
    if set(value) - {"family", "about", "kind", "where"}:
        return None, "value"
    name = value.get("family")
    family = EVENT_FAMILIES.get(name) if isinstance(name, str) else None
    if family is None:
        return None, "value.family"
    if not _strings(value, "about"):
        return None, "value.about"
    kind = _strings(value, "kind")
    if not kind or (family.kinds is not None and kind[0] not in family.kinds):
        return None, "value.kind"
    raw = value.get("where", [])
    if not isinstance(raw, list):
        return None, "value.where"
    where = []
    for index, entry in enumerate(raw):
        comparison, leaf = _comparison(entry)
        if comparison is None:
            return None, f"value.where.{index}{leaf}"
        if not declares(family, comparison.field):
            return None, f"value.where.{index}.field"
        where.append(comparison)
    return EventMatch(str(value["family"]), str(value["about"]), kind[0], tuple(where)), ""


def _strings(value: Mapping[str, object], *keys: str) -> tuple[str, ...] | None:
    vals = tuple(value.get(key) for key in keys)
    if all(isinstance(val, str) and val.strip() for val in vals):
        return tuple(val for val in vals if isinstance(val, str))
    return None


def decode_condition(form: str | None, value: object) -> ConditionValue | None:
    """Decode an act id, an explicit room message, an item event or an aggregate comparison."""
    if not isinstance(value, Mapping):
        return None
    if form == "act_event" and (parts := _strings(value, "act_id")):
        return ActEvent(parts[0])
    if form == "act_event" and value == {"own_delivery": True} and value["own_delivery"] is True:
        return OwnDelivery()
    if form == "identity_event" and (
        parts := _strings(value, "identity_id", "platform", "room")
    ):
        identity, platform, room = parts
        if "text" not in value:
            return IdentityEvent(identity, platform, room)
        if text := _strings(value, "text"):
            return IdentityEvent(identity, platform, room, text[0])
        return None
    if form == "event_match":
        return _event_match(value)[0]
    if form == "predicate" and (parts := _strings(value, "graph_id")):
        path = value.get("path")
        target = value.get("equals")
        if (
            isinstance(path, list) and path and all(isinstance(key, str) and key for key in path)
            and "equals" in value and (target is None or type(target) in (bool, str, int, float))
        ):
            return Predicate(parts[0], tuple(path), target)
    return None


def decode_condition_trigger(trigger: object) -> ConditionValue | None:
    if not isinstance(trigger, Mapping) or trigger.get("kind") != "condition":
        return None
    form = trigger.get("form")
    condition = decode_condition(form if isinstance(form, str) else None, trigger.get("value"))
    if isinstance(condition, IdentityEvent) and condition.text is None:
        return None
    return condition


#: The text fields each form's value needs, in the order a refusal names them.
_TEXT_FIELDS = {
    "identity_event": ("identity_id", "platform", "room"),
    "predicate": ("graph_id",),
}


def condition_value_field(form: str, value: object, *, said: bool = False) -> str | None:
    """Name the leaf under `value` that keeps this form from decoding, or None when it decodes."""
    decoded = decode_condition(form, value)
    unsaid = said and isinstance(decoded, IdentityEvent) and not decoded.text
    if decoded is not None and not unsaid:
        return None
    if not isinstance(value, Mapping):
        return "value"
    if form == "event_match":
        return _event_match(value)[1]
    if form == "act_event":
        return "value.own_delivery" if "own_delivery" in value else "value.act_id"
    texts = (*_TEXT_FIELDS.get(form, ()), *(("text",) if said else ()))
    blank = next((key for key in texts if not _strings(value, key)), None)
    if blank is not None:
        return f"value.{blank}"
    if form == "predicate":
        path = value.get("path")
        if not (isinstance(path, list) and path and all(isinstance(k, str) and k for k in path)):
            return "value.path"
        return "value.equals"
    return "value"


#: The condition forms a delivery trigger takes; event_match is a trigger form only.
TRIGGER_FORMS = ("act_event", "identity_event", "predicate", "event_match")


def location_trigger(trigger: object) -> bool:
    """True when a delivery trigger matches location rows, which only a location room may show."""
    condition = decode_condition_trigger(trigger)
    return isinstance(condition, EventMatch) and EVENT_FAMILIES[condition.family].location


def condition_trigger_field(trigger: Mapping[str, object]) -> str | None:
    """Name the leaf that keeps a condition trigger from decoding, or None when it decodes."""
    form = trigger.get("form")
    if form not in TRIGGER_FORMS:
        return "trigger.form"
    leaf = condition_value_field(str(form), trigger.get("value"), said=form == "identity_event")
    return None if leaf is None else f"trigger.{leaf}"


def ending_for(
    done_when: Truth, holds_while: Truth, drop_when: Truth,
) -> Ending | None:
    if done_when == "true":
        return "achieved"
    if drop_when == "true":
        return "dropped"
    if holds_while == "false":
        return "ceased"
    return None
