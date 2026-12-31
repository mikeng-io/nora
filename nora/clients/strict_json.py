"""JSON from outside this process, read so that no text of it can stop the program."""

from __future__ import annotations

import json
from typing import Any

#: Far deeper than any answer of the contract, and shallow enough for whatever walks the value.
MAX_DEPTH = 100


def _no_constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def parse_json(text: str | bytes) -> Any:
    """The value of `text`. Raises ValueError, which quotes nothing of it, for whatever is not
    JSON, is nested deeper than `MAX_DEPTH` or holds a number too long to read."""
    try:
        value = json.loads(text, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        raise ValueError("not JSON that can be read") from None
    level = [value]
    for _ in range(MAX_DEPTH):
        level = [part for one in level if isinstance(one, (dict, list))
                 for part in (one.values() if isinstance(one, dict) else one)]
        if not level:
            return value
    raise ValueError("nested too deeply")
