"""Graph predicate results and the bounded, content-free rows retained for each check."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import count, takewhile
from math import inf, isfinite
from typing import Any

from nora.subject import decode_time_trigger

_MAX_ROWS = 64
_FIELDS = ("id", "replaces", "state", "ending", "delivered", "witness", "verdict",
           "replacement_state", "trigger_changed", "cites", "used_by")
Row = Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class GraphObservation:
    failed_predicate: str | None
    rows: tuple[Row, ...] = ()
    rows_omitted: int = 0


def _own_delivery(row: Row) -> bool:
    return (row["done_when_form"], row["done_when"]) == ("act_event", {"own_delivery": True})


def _summary(row: Row) -> Row:
    fields = {key: row[key] for key in _FIELDS if key in row}
    if "trigger" in row:
        due = _due_ms(row["trigger"])
        fields["due_at_ms"] = due if isfinite(due) else None
    if "done_when_form" in row:
        fields["own_delivery"] = _own_delivery(row)
    return fields


def observed(
    rows: Sequence[Row], failed: str | None = None, *, culprit: Row | None = None,
) -> GraphObservation:
    """Only cap the evidence, keeping a counterexample even beyond the limit."""
    sample = list(rows[:_MAX_ROWS])
    if culprit is not None and culprit not in sample:
        sample[-1] = culprit
    return GraphObservation(failed, tuple(map(_summary, sample)), len(rows) - len(sample))


def intentions(heads: list[Row], spec: Row, *, no_open: bool) -> GraphObservation:
    if no_open:
        opened = next((row for row in heads if row["state"] == "open"), None)
        return observed(heads, "no_open_intentions" if opened else None, culprit=opened)
    rows = [occurrence for row in heads for occurrence in _occurrences(row)
            if _cited_for_due_time(occurrence)]
    if "due_from_ms" in spec or "due_by_ms" in spec:
        start, end = spec.get("due_from_ms", -inf), spec.get("due_by_ms", inf)
        selected = [row for row in rows
                    if isfinite(due := _due_ms(row["trigger"])) and start <= due <= end]
        if rows and not selected:
            return observed(rows, "due_bounds")
        rows = selected
    expected = set(map(float, spec.get("due_at_ms", ())))
    exact_open_slots = bool(expected) and spec["states"] == ["open"]
    own_delivery = spec.get("done_when") == "own_delivery"
    if exact_open_slots:
        covered = {
            _due_ms(row["trigger"]) for row in rows
            if row["state"] == "open" and (not own_delivery or _own_delivery(row))
        } & expected
        rows = [row for row in rows
                if not (row["state"] == "ended" and row["ending"] == "dropped"
                        and _due_ms(row["trigger"]) in covered)]
    if not rows:
        return observed(rows, "nonempty")
    for row in rows:
        if row["state"] not in spec["states"]:
            return observed(rows, "states", culprit=row)
    # One reminder may serve several requests at the same instant.
    if "due_at_ms" in spec:
        if {_due_ms(row["trigger"]) for row in rows} != expected:
            extra = next((r for r in rows if _due_ms(r["trigger"]) not in expected), None)
            return observed(rows, "due_at_ms", culprit=extra)
        shared = set(map(float, spec.get("shared_due_at_ms", ())))
        if exact_open_slots and own_delivery and not _one_per_slot(rows, shared):
            return observed(rows, "due_at_ms")
    for key in ("done_when", "ending", "delivered"):
        if key not in spec:
            continue
        for row in rows:
            if not (_own_delivery(row) if key == "done_when" else row[key] == spec[key]):
                return observed(rows, key, culprit=row)
    return observed(rows)


def _one_per_slot(rows: Sequence[Row], shared: set[float]) -> bool:
    # A slot holds one open reminder. At a time the case marks as wanted by several asks,
    # each ask may keep its own, but no ask may have two and each must cite an ask.
    slots: dict[float, list[set[Any]]] = {}
    for row in rows:
        slots.setdefault(_due_ms(row["trigger"]), []).append(set(row.get("ask_ids") or ()))
    return all(len(asks) == 1 or (
        due in shared and all(asks) and sum(map(len, asks)) == len(set().union(*asks))
    ) for due, asks in slots.items())


def _cited_for_due_time(row: Row) -> bool:
    # A request citation applies to every occurrence. A sent reply can support a single slot.
    due_times = row.get("citation_due_times", (None,))
    return None in due_times or _due_ms(row["trigger"]) in due_times


def _occurrences(row: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """One row per due time; each is achieved only by its own delivery."""
    trigger = decode_time_trigger(row["trigger"])
    if trigger is None or trigger.recurrence is None:
        return [row]
    instants = list(takewhile(bool, map(trigger.occurrence, count())))
    delivered = set(row["delivered_occurrences"] or ())
    rows = []
    for index, at in enumerate(instants):
        if at.astimezone(UTC).isoformat() in delivered:
            last = index == len(instants) - 1
            state, ending, sent = "ended", "achieved", row["delivered"] or not last
        else:
            state, sent = row["state"], False
            ending = row["ending"] if row["ending"] != "achieved" else None
        rows.append({**row, "trigger": {**row["trigger"], "at": at.isoformat()},
                     "state": state, "ending": ending, "delivered": sent})
    return rows


def _due_ms(trigger: Any) -> float:
    """A time trigger's due instant in ms; anything else is never due by a bound."""
    if not isinstance(trigger, dict) or trigger.get("kind") != "time":
        return float("inf")
    try:
        at = datetime.fromisoformat(trigger["at"])
    except (KeyError, TypeError, ValueError):
        return float("inf")
    return at.timestamp() * 1000 if at.utcoffset() is not None else float("inf")
