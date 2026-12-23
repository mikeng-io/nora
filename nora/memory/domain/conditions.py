"""Witness references and truth values shared by observe and verify."""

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
Op = Literal["equals", "present"]


@dataclass(frozen=True, slots=True)
class MatchFamily:
    """What one item family offers a trigger: its kinds, each with the fields its items carry."""

    kinds: Mapping[str, frozenset[str]]
    #: Its items are location rows: a trigger on it delivers only where location is on.
    location: bool = False
    #: Its items are a person's, so a trigger names that person's identity; else an entity.
    by_identity: bool = True


#: The closed registry of item families an item match reads. A new source is one entry here.
MATCH_FAMILIES: Mapping[str, MatchFamily] = {
    "presence": MatchFamily(
        {"stay_began": frozenset({"place"}), "stay_ended": frozenset({"place"}),
         "trip_began": frozenset(), "trip_ended": frozenset()}, location=True,
    ),
    "social": MatchFamily(
        dict.fromkeys(("story_frame", "post", "reel", "thread_post"), frozenset({"network"})),
    ),
    "watch": MatchFamily({"changed": frozenset()}, by_identity=False),
}


@dataclass(frozen=True, slots=True)
class Comparison:
    field: str
    op: Op
    #: Every declared field is text; None only with `present`.
    value: str | None = None


@dataclass(frozen=True, slots=True)
class ItemMatch:
    family: str
    about: str
    kind: str
    where: tuple[Comparison, ...] = ()


ConditionValue = ActEvent | OwnDelivery | IdentityEvent | Predicate | ItemMatch


def _comparison(raw: object) -> tuple[Comparison | None, str]:
    """Decode one `where` entry, or name its leaf that does not."""
    if not isinstance(raw, Mapping) or set(raw) - {"field", "op", "value"}:
        return None, ""
    op, value = raw.get("op"), raw.get("value")
    if not isinstance(op, str) or op not in get_args(Op):
        return None, ".op"
    if not ("value" not in raw if op == "present" else _strings(raw, "value")):
        return None, ".value"
    field = str(raw.get("field"))
    if field == "network" and isinstance(value, str):
        value = value.strip().casefold()  # Shown as Instagram, recorded as instagram.
    return Comparison(field, cast(Op, op), cast(str | None, value)), ""


def _item_match(value: Mapping[str, object]) -> tuple[ItemMatch | None, str]:
    """Decode an item match, or name the leaf under `value` that keeps it from decoding."""
    if set(value) - {"family", "about", "kind", "where"}:
        return None, "value"
    name = value.get("family")
    family = MATCH_FAMILIES.get(name) if isinstance(name, str) else None
    if family is None:
        return None, "value.family"
    if not _strings(value, "about"):
        return None, "value.about"
    kind = _strings(value, "kind")
    if not kind or kind[0] not in family.kinds:
        return None, "value.kind"
    raw = value.get("where", [])
    if not isinstance(raw, list):
        return None, "value.where"
    where: list[Comparison] = []
    for index, entry in enumerate(raw):
        comparison, leaf = _comparison(entry)
        if comparison is None:
            return None, f"value.where.{index}{leaf}"
        # An item carries one value for a field, so two comparisons on it never both match.
        if comparison.field not in family.kinds[kind[0]] or any(
            comparison.field == other.field for other in where
        ):
            return None, f"value.where.{index}.field"
        where.append(comparison)
    return ItemMatch(str(value["family"]), str(value["about"]), kind[0], tuple(where)), ""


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
    if form == "item_match":
        return _item_match(value)[0]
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
    if form == "item_match":
        return _item_match(value)[1]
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


#: The condition forms a delivery trigger takes; item_match is a trigger form only.
TRIGGER_FORMS = ("act_event", "identity_event", "predicate", "item_match")


def location_trigger(trigger: object) -> bool:
    """True when a delivery trigger matches location rows, which only a location room may show."""
    condition = decode_condition_trigger(trigger)
    return isinstance(condition, ItemMatch) and MATCH_FAMILIES[condition.family].location


def trigger_identity(trigger: object) -> str | None:
    """The identity an item match on a person's items names, which must be a known one."""
    condition = decode_condition_trigger(trigger)
    if isinstance(condition, ItemMatch) and MATCH_FAMILIES[condition.family].by_identity:
        return condition.about
    return None


def awaited_person(trigger: object) -> str | None:
    """The identity of the person whose acts a delivery trigger waits for, or None."""
    condition = decode_condition_trigger(trigger)
    if isinstance(condition, IdentityEvent):
        return condition.identity_id
    return trigger_identity(trigger)


def trigger_places(trigger: object) -> tuple[str, ...]:
    """The places an item match compares with, each by the graph ID its items carry."""
    condition = decode_condition_trigger(trigger)
    if not isinstance(condition, ItemMatch):
        return ()
    return tuple(c.value for c in condition.where if c.field == "place" and c.value is not None)


def trigger_entity(trigger: object) -> str | None:
    """The watched entity an item match on a watch's results names, by its graph ID."""
    condition = decode_condition_trigger(trigger)
    if isinstance(condition, ItemMatch) and not MATCH_FAMILIES[condition.family].by_identity:
        return condition.about
    return None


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
