"""The list of operations a commit tool publishes, and how it reads one sent as text."""

import json
from collections.abc import Callable
from typing import Any

from pydantic_core import core_schema


def _as_list(raw: object) -> object:
    """A list sent as text, as a model that writes True for true sends it: read where it is JSON."""
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except ValueError:
        raise ValueError(
            "operations arrived as text that is not JSON. Send a list, and write true, not True. "
            "A new reminder needs no condition: leave it out.") from None


#: What a trigger's time and a series' end must hold, said on the field itself: said elsewhere,
#: the weekday was left out and a reminder was set for the wrong day.
_TIME_FIELDS = {
    "at": "The weekday they mean, then the ISO time with offset, such as "
        "Fri 2025-10-03T15:00+08:00.",
    "until": "When it ends, included: ISO time with offset. Always give this or count, a year from "
        "now if they gave no end, ten for a yearly one.",
}


def _describe_times(node: Any, resolve: Callable[[dict], dict]) -> None:
    """Describe the time fields of every time trigger published under `node`."""
    if isinstance(node, dict):
        node = resolve(node) if "$ref" in node else node
        timed = node.get("properties", {})
        if "every" in timed or timed.get("kind", {}).get("const") == "time":
            for name in _TIME_FIELDS.keys() & timed.keys():
                timed[name] = {"description": _TIME_FIELDS[name], **timed[name]}
    for part in node.values() if isinstance(node, dict) else node if isinstance(node, list) else ():
        _describe_times(part, resolve)


def operation_list(item: Any) -> Any:
    """A published list of `item`; a type, as Strands drops a validator annotated on an argument."""
    class Operations(list):
        @classmethod
        def __get_pydantic_core_schema__(cls, _source: Any, handler: Any) -> Any:
            return core_schema.no_info_before_validator_function(_as_list, handler(list[item]))

        @classmethod
        def __get_pydantic_json_schema__(cls, schema: Any, handler: Any) -> Any:
            published = handler(schema)
            _describe_times(published, handler.resolve_ref_schema)
            return published

    return Operations
