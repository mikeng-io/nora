"""Witness references and truth values shared by observe and verify."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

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


ConditionValue = ActEvent | OwnDelivery | IdentityEvent | Predicate


def _strings(value: Mapping[str, object], *keys: str) -> tuple[str, ...] | None:
    vals = tuple(value.get(key) for key in keys)
    if all(isinstance(val, str) and val.strip() for val in vals):
        return tuple(val for val in vals if isinstance(val, str))
    return None


def decode_condition(form: str | None, value: object) -> ConditionValue | None:
    """Decode an act id, an explicit room message, or an aggregate field comparison."""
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


def condition_trigger_field(trigger: Mapping[str, object]) -> str | None:
    """Name the leaf that keeps a condition trigger from decoding, or None when it decodes."""
    form = trigger.get("form")
    if form not in ("act_event", "identity_event", "predicate"):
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
