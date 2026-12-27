"""How a line of a live call is marked in the record: what it says is a reading of sound, and
whether it is still being said."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, Literal

SPOKEN_KEY = "spoken"
SpokenState = Literal["open", "settled", "cut_off"]


def call_handle(pass_id: str, ordinal: int | str) -> str:
    """The name of the call's `ordinal`th line, or with "" what the names of all of them begin
    with."""
    return f"call:{pass_id}:{ordinal}"


def call_hold(person_id: str) -> str:
    """What one person's live call holds while it is open: they have one at a time."""
    return f"call:{person_id}"


def spoken_envelope(pass_id: str, ordinal: int) -> dict[str, Any]:
    """What `raw_json` of a line that has just begun holds."""
    return {"voice": True, "message_id": call_handle(pass_id, ordinal),
            SPOKEN_KEY: {"call": pass_id, "state": "open"}}


def _mark(raw_json: str | None) -> dict[str, Any]:
    raw = json.loads(raw_json) if raw_json and f'"{SPOKEN_KEY}"' in raw_json else {}
    mark = raw.get(SPOKEN_KEY) if isinstance(raw, dict) else None
    return mark if isinstance(mark, dict) else {}


def said_in_call(raw: Mapping[str, Any]) -> bool:
    """Whether a message is a line of a live call, by its envelope. A turn that answers one is a
    call request: a voice asked, which may be anybody's and may have been misheard."""
    return isinstance(raw.get(SPOKEN_KEY), dict)


def spoken_state(raw_json: str | None) -> SpokenState | None:
    """Where a call's line stands; None for a line that was not said in a call."""
    state = _mark(raw_json).get("state")
    return state if state in ("open", "settled", "cut_off") else None
