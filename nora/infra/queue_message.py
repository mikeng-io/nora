"""What a queue wraps around a message it hands to a function, taken off."""

from __future__ import annotations

import json
from typing import Any


def unwrapped(body: Any) -> Any:
    """The message inside an AWS queue's event, or `body` itself when no queue wrapped it. Raises
    ValueError for a batch: one answer cannot stand for several messages."""
    if not (isinstance(body, dict) and "Records" in body):
        return body
    [record] = body["Records"]
    return json.loads(record["body"])
