"""Plan what the cutover catch-up owes production's reminders and disputes, without any SQL.

Production sends on its own only from `reminders`, so each open reminder becomes one intention made
from its own row. Nothing is matched with the graph's intentions: they share no key with a reminder.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Literal

from nora.domain.reminders import PROACTIVE_KIND, Reminder, ReminderState, plan_successor
from nora.domain.ticks import due_tick_of_at, tick_of_at
from nora.memory.domain.cutover_rules import GraphImportError

#: What the operator says of a reminder that was due by the stop and has no outcome.
DueVerdict = Literal["sent", "send"]
Question = Literal["due", "no_room", "dispute"]


@dataclass(frozen=True, slots=True)
class Place:
    unit: str
    room: str


@dataclass(frozen=True, slots=True, order=True)
class SettleQuestion:
    """A case only the operator can decide, by the id of the production row."""

    question: Question
    row: str


@dataclass(frozen=True, slots=True)
class SettleRulings:
    due: Mapping[str, DueVerdict] = field(default_factory=dict)
    #: The claims a pre-graph dispute or forget request reaches; empty when it reaches none.
    disputes: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Obligation:
    """One intention the result owes: `key` derives its id, `trigger` is its whole schedule."""

    key: str
    reminder: Reminder
    place: Place
    trigger: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class ReminderPlan:
    owed: tuple[Obligation, ...]
    questions: tuple[SettleQuestion, ...]
    proactive: int


def reminder_trigger(row: Reminder) -> dict[str, Any]:
    """Start at the row's own occurrence, with the anchor, offset and number that remain."""
    trigger: dict[str, Any] = {"kind": "time", "at": row.due_at.isoformat(), "zone": "UTC"}
    if (series := row.series) is None:
        return trigger
    rule = series.rule
    trigger["zone"] = rule.tz
    trigger["recurrence"] = {
        "every": rule.every.value, "interval": rule.interval,
        "count": rule.count - series.occurrence, "anchor": series.anchor_at.isoformat(),
        "offset": series.occurrence,
        **({} if rule.until is None else {"until": rule.until.isoformat()}),
    }
    return trigger


def plan_reminders(
    rows: Iterable[tuple[Reminder, Place | None]], *, stop: datetime, rulings: SettleRulings,
) -> ReminderPlan:
    """Owe each open reminder's next occurrence, and a due one only as the operator rules."""
    owed: list[Obligation] = []
    asked: list[SettleQuestion] = []
    proactive = 0

    def owe(key: str, row: Reminder, place: Place) -> None:
        owed.append(Obligation(key, row, place, reminder_trigger(row)))

    for row, place in sorted(rows, key=lambda item: (item[0].due_at, str(item[0].id))):
        if row.state not in (ReminderState.PENDING, ReminderState.FIRING):
            continue
        if row.kind == PROACTIVE_KIND:
            proactive += 1
            continue
        if place is None:
            asked.append(SettleQuestion("no_room", str(row.id)))
            continue
        firing = row.state is ReminderState.FIRING
        # Production's clock floors the instant: a row is due once its tick has started.
        if not firing and due_tick_of_at(row.due_at) > tick_of_at(stop):
            owe(str(row.id), row, place)
            continue
        asked.append(SettleQuestion("due", str(row.id)))
        verdict = rulings.due.get(str(row.id))
        if verdict is None:
            continue
        if verdict == "send":
            owe(f"{row.id}/once", replace(row, series=None), place)
        # Claiming a row wrote its series' next row, so an interrupted one goes on from there.
        if not firing and (going_on := plan_successor(row, now=stop)) is not None:
            owe(str(going_on.id), going_on, place)
    return ReminderPlan(tuple(owed), tuple(sorted(asked)), proactive)


def _answered(rulings: SettleRulings) -> set[SettleQuestion]:
    return {SettleQuestion("due", key) for key in rulings.due} | {
        SettleQuestion("dispute", key) for key in rulings.disputes
    }


def waiting(
    questions: Iterable[SettleQuestion], rulings: SettleRulings,
) -> tuple[SettleQuestion, ...]:
    """The cases still without a ruling. No ruling answers a room no unit holds."""
    return tuple(sorted(set(questions) - _answered(rulings)))


def require_ruled(questions: Iterable[SettleQuestion], rulings: SettleRulings) -> None:
    """Refuse an unanswered question."""
    if left := waiting(questions, rulings):
        raise GraphImportError(
            "unruled", f"{len(left)} case(s) wait for the operator",
            details=tuple(f"{q.question}:{q.row}" for q in left),
        )


def refuse_wrong_rulings(questions: Iterable[SettleQuestion], rulings: SettleRulings) -> None:
    """Refuse a ruling no question asked for, and a word that isn't one of the rulings."""
    wrong = sorted(_answered(rulings) - set(questions))
    wrong += [SettleQuestion("due", k) for k, v in rulings.due.items() if v not in ("sent", "send")]
    if wrong:
        raise GraphImportError(
            "invalid_ruling", f"{len(wrong)} ruling(s) answer no listed case",
            details=tuple(f"{q.question}:{q.row}" for q in wrong),
        )
