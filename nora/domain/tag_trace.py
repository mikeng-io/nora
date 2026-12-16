"""Preserve the complete turn for debrief without semantic filtering. Keep prior Standing
separate from the trace.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from .models import TranscriptRow

# This persisted SQL outcome identifies a delivery, including fallbacks.
TOOL_DELIVERY_OUTCOME = "send_reply"

VALID_OUTCOMES = frozenset({
    TOOL_DELIVERY_OUTCOME,
    "recovered",
    "silent",
    "vetoed",
    "timeout",
    "llm_error",
})


@dataclass(frozen=True, slots=True)
class TagTrace:
    tag_id: str
    conversation_id: str
    messages: tuple[dict[str, Any], ...]
    transcript: tuple[TranscriptRow, ...]
    outcome: str
    created_at: int
    started_at: int | None = None
    occasion: str = "tag"
    platform: str = ""
    unit: str | None = None
    bound_rooms: tuple[str, ...] = ()
    requirements: dict[str, Any] = field(default_factory=dict)
    sent_message_ids: tuple[int, ...] = ()
    turn_id: int | None = field(default=None, compare=False)

    @property
    def handle(self) -> str | None:
        return f"t{self.turn_id}" if self.turn_id is not None else None

    def __post_init__(self) -> None:
        if self.outcome not in VALID_OUTCOMES:
            raise ValueError(
                f"outcome must be one of {sorted(VALID_OUTCOMES)}, got "
                f"{self.outcome!r}"
            )


@dataclass(frozen=True, slots=True)
class FactItem:
    """One toolUse/toolResult pair pulled structurally out of a turn's
    Record — a projected fact with its provenance, never a raw transcript."""

    name: str
    call_id: str
    arguments: dict[str, Any] = field(default_factory=dict)
    result: dict[str, Any] | None = None
    requirements: tuple[Any, ...] = ()
    turn_id: int | None = None
    handle: str | None = None
    tag_id: str = ""
    occasion: str = ""
    created_at: int = 0
    #: (created_at, turn_id, message index, block index) — the ordering that
    #: makes a LATER call inside one trace newer than an earlier one.
    ordinal: tuple[int, int, int, int] = (0, 0, 0, 0)


@dataclass(frozen=True, slots=True)
class TurnFacts:
    """Bound accepted conclusions separately so displaying them cannot displace unresolved items
    or competing observations.
    """

    open_items: tuple[FactItem, ...] = ()
    capped: bool = False


def tool_result_status(result: dict[str, Any] | None) -> str:
    """The status a recorded toolResult carries — `{json:{status}}` or a
    legitimate `{text: <json-string>}` payload; malformed/missing is
    `unknown`, never a guessed ok."""
    if not isinstance(result, dict):
        return "unknown"
    content = result.get("content")
    if not isinstance(content, (list, tuple)):
        return "unknown"
    for block in content:
        if isinstance(block, dict):
            if isinstance(block.get("json"), dict):
                status = block["json"].get("status")
                return status if isinstance(status, str) and status in _FACT_STATUSES else "unknown"
            if isinstance(block.get("text"), str):
                try:
                    payload = json.loads(block["text"])
                except (ValueError, TypeError):
                    return "unknown"
                if isinstance(payload, dict):
                    status = payload.get("status")
                    return (
                        status if isinstance(status, str) and status in _FACT_STATUSES
                        else "unknown"
                    )
                return "unknown"
    return "unknown"


_OPEN_STATUSES = frozenset({"unresolved", "refused", "unavailable", "unknown"})
_FACT_STATUSES = _OPEN_STATUSES | {"ok"}


def fact_key(item: FactItem) -> tuple[str, str, str, str]:
    """The identity a fact is reduced by — (name, subject, action); an
    unresolvable identity keeps its unique call identity so unrelated
    failures never coalesce."""
    subject = str(item.arguments.get("subject") or "")
    action = str(item.arguments.get("action") or "")
    if subject and action:
        return (item.name, "subject", subject, action)
    return (item.name, "call", item.tag_id, item.call_id)


def reduce_turn_facts(
    items: Sequence[FactItem], *, open_cap: int,
) -> TurnFacts:
    """Fold latest results per key, breaking same-trace ties by block order. Success closes only
    the corresponding key.
    """
    latest: dict[tuple[str, str, str, str], FactItem] = {}
    for item in items:
        key = fact_key(item)
        prior = latest.get(key)
        if prior is None or item.ordinal > prior.ordinal:
            latest[key] = item
    open_items = sorted(
        (i for i in latest.values()
         if tool_result_status(i.result) in _OPEN_STATUSES),
        key=lambda i: i.ordinal, reverse=True,
    )
    return TurnFacts(
        open_items=tuple(open_items[:open_cap]),
        capped=len(open_items) > open_cap,
    )
