"""Match production's reminders with the imported graph's open intentions, without any SQL.

Production delivers from `reminders` and the release only from intentions that choose their moment.
The plan leaves exactly one such intention for each promise production would still keep.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Literal

from nora.domain.reminders import PROACTIVE_KIND, Reminder, ReminderState, plan_successor
from nora.domain.ticks import due_tick_of_at
from nora.memory.domain.cutover_rules import GraphImportError
from nora.memory.domain.time_trigger import TimeTrigger, decode_time_trigger

#: What the operator says of a reminder that was due by the stop but has no outcome.
DueVerdict = Literal["sent", "send"]
Ending = Literal["achieved", "dropped", "leaked"]
#: Whether a promise stands although its words were withdrawn from the graph.
WithdrawnVerdict = Literal["keep", "drop"]
Question = Literal["due", "several", "no_room", "withdrawn"]
_ENDINGS: Mapping[ReminderState, Ending] = {
    ReminderState.DONE: "achieved",
    ReminderState.CANCELLED: "dropped",
    ReminderState.FAILED: "leaked",
}


@dataclass(frozen=True, slots=True)
class Place:
    unit: str
    room: str


@dataclass(frozen=True, slots=True)
class ProductionReminder:
    """One row of `reminders`. `place` is None when no unit has its room."""

    row: Reminder
    place: Place | None


@dataclass(frozen=True, slots=True)
class OpenIntention:
    """An open intention that chooses its moment. A trigger that isn't a time never matches."""

    id: str
    place: Place
    owed_to: str
    trigger: Mapping[str, Any]


@dataclass(frozen=True, slots=True, order=True)
class ReminderQuestion:
    """A case only the operator can decide, by the id of the reminder."""

    question: Question
    reminder: str


@dataclass(frozen=True, slots=True)
class ReminderRulings:
    due: Mapping[str, DueVerdict] = field(default_factory=dict)
    #: The intention that stands for a reminder several intentions match.
    chosen: Mapping[str, str] = field(default_factory=dict)
    withdrawn: Mapping[str, WithdrawnVerdict] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Kept:
    """The one intention of a promise: its id, or None when it has to be created."""

    reminder: Reminder
    place: Place
    trigger: Mapping[str, Any]
    intention: str | None


@dataclass(frozen=True, slots=True)
class Ended:
    intention: str
    place: Place
    ending: Ending
    at: datetime


@dataclass(frozen=True, slots=True)
class ReminderPlan:
    kept: tuple[Kept, ...]
    ended: tuple[Ended, ...]
    #: Intentions no promise stands behind. They stay open and come up only with their subject.
    silenced: tuple[OpenIntention, ...]
    questions: tuple[ReminderQuestion, ...]
    unruled: tuple[ReminderQuestion, ...]
    proactive: int


def reminder_trigger(row: Reminder) -> dict[str, Any]:
    """Start at the row's own occurrence, with the number of occurrences that remain."""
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


def _cadence(schedule: TimeTrigger) -> tuple[object, ...] | None:
    rule = schedule.recurrence
    return None if rule is None else (rule.every, rule.interval, rule.tz)


def _same_schedule(row: Reminder, trigger: Mapping[str, Any]) -> bool:
    """The intention repeats the same way and has an occurrence in the reminder's due minute."""
    theirs, ours = decode_time_trigger(trigger), decode_time_trigger(reminder_trigger(row))
    if theirs is None or ours is None or _cadence(theirs) != _cadence(ours):
        return False
    tick = due_tick_of_at(row.due_at)
    before, after = theirs.occurrences_around(row.due_at)
    return any(at is not None and due_tick_of_at(at) == tick for at in (before, after))


def _matching(
    row: Reminder, place: Place, intentions: Iterable[OpenIntention],
) -> list[OpenIntention]:
    return [
        item for item in intentions
        if item.place == place and item.owed_to == row.requester_person_id
        and _same_schedule(row, item.trigger)
    ]


class _Planner:
    def __init__(
        self, intentions: Iterable[OpenIntention], withdrawn: Iterable[OpenIntention],
        rulings: ReminderRulings, stop: datetime,
    ) -> None:
        self.withdrawn = tuple(withdrawn)
        self.free = {item.id: item for item in sorted(intentions, key=lambda i: i.id)}
        self.rulings, self.stop = rulings, stop
        self.kept: list[Kept] = []
        self.ended: list[Ended] = []
        self.questions: dict[ReminderQuestion, bool] = {}

    def ask(self, question: Question, row: Reminder, *, ruled: bool) -> None:
        self.questions[ReminderQuestion(question, str(row.id))] = ruled

    def matching(self, row: Reminder, place: Place) -> list[OpenIntention]:
        return _matching(row, place, self.free.values())

    def settle_due(self, item: ProductionReminder) -> tuple[Reminder | None, Reminder | None]:
        """What goes on after the operator's word on a row due by the stop: (series, one to send).

        The ruled occurrence is sent once, apart from its series, which resumes after the stop as
        production's successor would, so occurrences it missed don't all come due at once.
        """
        row = item.row
        if row.state is not ReminderState.FIRING and due_tick_of_at(row.due_at) > due_tick_of_at(
            self.stop,
        ):
            return row, None
        verdict = self.rulings.due.get(str(row.id))
        self.ask("due", row, ruled=verdict is not None)
        if row.state is ReminderState.FIRING:
            row = replace(row, series=None)
        if verdict is None:
            return None, None
        going_on = plan_successor(row, now=self.stop)
        return going_on, replace(row, series=None) if verdict == "send" else None

    def keep(
        self, row: Reminder, place: Place, matched: list[OpenIntention], asked: Reminder,
    ) -> None:
        """`asked` is the row as production holds it, before the operator moved it on."""
        chosen = matched[0] if len(matched) == 1 else None
        if len(matched) > 1:
            wanted = self.rulings.chosen.get(str(row.id))
            chosen = next((item for item in matched if item.id == wanted), None)
            self.ask("several", row, ruled=chosen is not None)
            if chosen is None:
                return
        if chosen is not None:
            del self.free[chosen.id]
        elif _matching(asked, place, self.withdrawn):
            verdict = self.rulings.withdrawn.get(str(row.id))
            self.ask("withdrawn", row, ruled=verdict is not None)
            if verdict != "keep":
                return
        self.kept.append(Kept(
            row, place, reminder_trigger(row), None if chosen is None else chosen.id,
        ))

    def end(self, matched: list[OpenIntention], ending: Ending, row: Reminder) -> None:
        for item in matched:
            del self.free[item.id]
            self.ended.append(Ended(item.id, item.place, ending, row.fired_at or row.due_at))


def plan_reminders(
    reminders: Iterable[ProductionReminder], intentions: Iterable[OpenIntention], *,
    withdrawn: Iterable[OpenIntention], stop: datetime, rulings: ReminderRulings,
) -> ReminderPlan:
    """Plan every unit at once: the open promises first, then the ended ones, then what is left.

    A promise whose only match is in `withdrawn` isn't made again before the operator says so.
    """
    planner = _Planner(intentions, withdrawn, rulings, stop)
    proactive = 0
    opened: list[ProductionReminder] = []
    closed: dict[object, ProductionReminder] = {}
    live_series = set()
    #: Series with an open row, pending or interrupted: their earlier rows end nothing.
    open_series = set()
    for item in sorted(reminders, key=lambda i: (i.row.due_at, str(i.row.id))):
        row = item.row
        if row.kind == PROACTIVE_KIND:
            proactive += row.state in (ReminderState.PENDING, ReminderState.FIRING)
        elif row.state in _ENDINGS:
            closed[row.series.id if row.series else row.id] = item
        else:
            opened.append(item)
            if row.series:
                open_series.add(row.series.id)
                if row.state is ReminderState.PENDING:
                    live_series.add(row.series.id)
    # Claiming a row wrote the next one of its series, so an interrupted one stands alone.
    opened = [
        replace(item, row=replace(item.row, series=None))
        if item.row.state is ReminderState.FIRING and item.row.series
        and item.row.series.id in live_series else item
        for item in opened
    ]
    # Open promises choose first, so an ended one that shares their minute can't take an intention.
    spoken: dict[str, list[OpenIntention]] = defaultdict(list)
    for item in opened:
        if item.place is not None:
            spoken[str(item.row.id)] = planner.matching(item.row, item.place)
    for item in opened:
        if item.place is None:
            planner.ask("no_room", item.row, ruled=False)
            continue
        matched = [i for i in spoken[str(item.row.id)] if i.id in planner.free]
        going_on, once = planner.settle_due(item)
        if going_on is not None:
            planner.keep(going_on, item.place, matched, item.row)
        if once is not None:
            # The series kept the matching intention; with none left, the sending takes it.
            planner.keep(once, item.place, [] if going_on else matched, item.row)
        elif going_on is None and rulings.due.get(str(item.row.id)) == "sent":
            planner.end(matched, "achieved", item.row)
    for key, item in closed.items():
        if key not in open_series and item.place is not None:
            matched = planner.matching(item.row, item.place)
            planner.end(matched, _ENDINGS[item.row.state], item.row)
    _refuse_unused(planner, rulings)
    questions = planner.questions
    return ReminderPlan(
        tuple(planner.kept), tuple(planner.ended), tuple(planner.free.values()),
        tuple(sorted(questions)), tuple(sorted(q for q, ruled in questions.items() if not ruled)),
        proactive,
    )


def _refuse_unused(planner: _Planner, rulings: ReminderRulings) -> None:
    """A ruling on a reminder nobody asked about, or on an intention that doesn't match it."""
    ruled = {q for q, answered in planner.questions.items() if answered}
    wrong = [f"due:{r}" for r in rulings.due if ReminderQuestion("due", r) not in ruled]
    wrong += [f"several:{r}" for r in rulings.chosen if ReminderQuestion("several", r) not in ruled]
    wrong += [
        f"withdrawn:{r}" for r in rulings.withdrawn
        if ReminderQuestion("withdrawn", r) not in ruled
    ]
    if wrong:
        raise GraphImportError(
            "invalid_ruling", f"{len(wrong)} reminder ruling(s) don't fit a listed case",
            details=tuple(sorted(wrong)),
        )
