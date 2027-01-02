"""A thread: one matter going on, assembled on read from rows the viewer may see.

Pure rules over admitted rows (docs/design/web/threads.md): which row anchors a thread,
whether a settled one was a thread, its address, and code's order. Nothing stores a thread.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from nora.domain.api import InvalidCursorError, decode_cursor, encode_cursor
from nora.memory.domain.conditions import IdentityEvent, awaited_person, decode_condition
from nora.memory.domain.matters import MATTERS, is_matter, on_list, stored_day
from nora.memory.domain.operations import StopRefusal
from nora.memory.domain.query_engine import GraphRow
from nora.memory.domain.time_trigger import aware_instant, decode_time_trigger

_SETTLED_CLAIM = frozenset({"ended", "retired"})


def is_open_intention(row: GraphRow) -> bool:
    return row.kind == "intention" and row.state == "open" and not row.deleted_source


def is_situation(row: GraphRow) -> bool:
    return row.kind == "claim" and row.part == "situation" and not row.deleted_source


def is_open(row: GraphRow) -> bool:
    """An open intention, or a situation not yet closed."""
    return is_open_intention(row) or (is_situation(row) and row.state == "live")


def is_settled(row: GraphRow) -> bool:
    """An intention ended by its outcome, or a situation closed."""
    if row.kind == "intention":
        return row.state == "ended" and not row.deleted_source
    return is_situation(row) and row.state in _SETTLED_CLAIM


def ended_at(row: GraphRow) -> datetime | None:
    """When a settled row ended: an intention's `ended_at`, a situation's valid time end."""
    if row.kind == "intention":
        return row.ended_at
    return row.valid_to


def is_open_matter(
    row: GraphRow, resting: Iterable[GraphRow], now: datetime, zone: ZoneInfo,
) -> bool:
    """An open situation that still wants something or is still to come."""
    image = row.image or {}
    sort = _text(image, "sort")
    return is_open(row) and is_situation(row) and is_matter(
        sort, aware_instant(image.get("valid_from")), row.valid_to, now, zone=zone,
        held=any(is_open_intention(source) for source in resting),
        due=stored_day(image.get("due")))


def said_at(row: GraphRow) -> datetime | None:
    """When this revision of a row was written."""
    return row.event_time or row.asserted_at


def is_past(
    row: GraphRow, resting: Iterable[GraphRow], now: datetime, zone: ZoneInfo, *newer: GraphRow,
) -> bool:
    """Whether a matter is no longer going on, though nobody closed it. `newer` are its parts:
    what was said of one was said of the matter."""
    times = [at for one in (row, *newer) if (at := said_at(one)) is not None]
    image = row.image or {}
    return not on_list(aware_instant(image.get("valid_from")), row.valid_to,
                       max(times, default=None), now, zone=zone,
                       due=stored_day(image.get("due")),
                       held=any(is_open_intention(source) for source in resting))


def is_anchor(
    row: GraphRow, parents: Iterable[GraphRow], resting: Iterable[GraphRow], now: datetime,
    zone: ZoneInfo,
) -> bool:
    """Whether an open row is a thread that its own address reaches: an intention that serves no
    open one, or a matter. `parents` and `resting` are what the viewer may see, at their current
    revision."""
    if is_open_intention(row):
        return not any(is_open_intention(parent) for parent in parents)
    return is_open_matter(row, resting, now, zone)


def is_listed(
    row: GraphRow, behind: Iterable[GraphRow], above: Iterable[GraphRow],
    resting: Mapping[str, Iterable[GraphRow]], parts: Mapping[str, Iterable[GraphRow]],
    now: datetime, zone: ZoneInfo,
) -> bool:
    """Whether an open anchor stands in the list by itself: an intention that rests on a matter is
    its next step, and a matter that hangs under another that goes on is a part of it."""
    if is_open_intention(row):
        return not any(is_open_matter(matter, (row,), now, zone) for matter in behind)
    return not matters_over(row, above, resting, parts, now, zone)


def matters_over(
    row: GraphRow, matters: Iterable[GraphRow], resting: Mapping[str, Iterable[GraphRow]],
    parts: Mapping[str, Iterable[GraphRow]], now: datetime, zone: ZoneInfo,
) -> tuple[GraphRow, ...]:
    """The matters that go on among those a step rests on or a part hangs under. A word of any
    of its `parts` keeps one going."""
    return tuple(matter for matter in matters
                 if is_open_matter(
                     matter, held := (row, *resting.get(matter.graph_id, ())), now, zone)
                 and not is_past(matter, held, now, zone, row, *parts.get(matter.graph_id, ())))


def is_part(row: GraphRow, now: datetime, zone: ZoneInfo) -> bool:
    """Whether what hangs under a matter is told inside it: an open matter, or one that ended."""
    return is_open_matter(row, (), now, zone) or (
        is_situation(row) and row.state == "ended" and _text(row.image, "sort") in MATTERS)


def earlier_parts(
    parts: Iterable[GraphRow], now: datetime, zone: ZoneInfo,
) -> frozenset[str]:
    """Which of a matter's parts, given newest first, no longer say how it stands: those that are
    over, and those with a newer part of the same sort."""
    said: set[str | None] = set()
    earlier = set()
    for row in parts:
        sort = _text(row.image, "sort")
        if sort in said or is_past(row, (), now, zone):
            earlier.add(row.graph_id)
        else:
            said.add(sort)
    return frozenset(earlier)


def was_anchor(row: GraphRow, parents: Iterable[GraphRow]) -> bool:
    """A settled intention is a thread only when nothing open it served outlived it, and a settled
    situation unless it was only noticed. An unknown end time is no thread."""
    end = ended_at(row) if is_settled(row) else None
    if end is None:
        return False
    if row.kind != "intention":
        return (sort := _text(row.image, "sort")) is None or sort in MATTERS
    for other in parents:
        if other.kind != "intention" or other.deleted_source:
            continue
        if other.state == "open":
            return False
        other_end = ended_at(other)
        if other.state == "ended" and (other_end is None or other_end > end):
            return False
    return True


def stop_refusal(row: GraphRow, viewer_ids: frozenset[str]) -> StopRefusal | None:
    """Why the viewer may not stop the thread this row anchors, or None when they may: what is
    owed to them alone, or an alert that waits for their own acts, whoever asked for it. A
    situation is owed to nobody, and what Nora owes herself to no person."""
    if not is_open(row):
        return "already_ended"
    if row.kind == "intention" and awaited_person(
            (row.image or {}).get("trigger")) in viewer_ids:
        return None
    owed = _text(row.image, "owed_to") if row.kind == "intention" else None
    if owed is None or owed == "nora":
        return "owed_to_no_one_person"
    return None if owed in viewer_ids else "owed_to_someone_else"


def due_at(row: GraphRow, now: datetime) -> datetime | None:
    """An open intention's scheduled delivery: the next one, or the last if none follows,
    because a due intention is never left unresolved."""
    trigger = decode_time_trigger((row.image or {}).get("trigger"))
    if trigger is None:
        return None
    before, after = trigger.occurrences_around(now)
    return after or before


def owed_at(intentions: Iterable[GraphRow], now: datetime) -> datetime | None:
    """The earliest due delivery or window-ending deadline among open intentions."""
    times = [
        at
        for row in intentions if is_open_intention(row)
        for at in (due_at(row, now), aware_instant(_text(row.image, "deadline")))
        if at is not None
    ]
    return min(times, default=None)


def waits_on(intentions: Iterable[GraphRow], viewer_ids: frozenset[str]) -> bool:
    """Whether an open intention is done when the viewer says something not yet said."""
    for row in intentions:
        form = _text(row.image, "done_when_form")
        condition = decode_condition(form, (row.image or {}).get("done_when"))
        if (
            is_open_intention(row) and isinstance(condition, IdentityEvent)
            and condition.identity_id in viewer_ids
        ):
            return True
    return False


@dataclass(frozen=True, slots=True)
class ThreadKey:
    """Code's order of threads: each key only breaks ties of the one before."""

    owed_at: datetime | None
    waits: bool
    changed_at: datetime
    address: str

    def sort(self) -> tuple[Any, ...]:
        owed = self.owed_at or datetime.max.replace(tzinfo=UTC)
        return (self.owed_at is None, owed, not self.waits, -self.changed_at.timestamp(),
                self.address)

    def cursor(self) -> str:
        return encode_cursor({
            "o": self.owed_at.isoformat() if self.owed_at else None, "w": self.waits,
            "c": self.changed_at.isoformat(), "a": self.address,
        })

    @classmethod
    def from_cursor(cls, token: str) -> ThreadKey:
        data = decode_cursor(token)
        owed, changed = data.get("o"), aware_instant(data.get("c"))
        address, waits = data.get("a"), data.get("w")
        if (
            set(data) != {"o", "w", "c", "a"} or changed is None or not isinstance(address, str)
            or not isinstance(waits, bool) or (owed is not None and aware_instant(owed) is None)
        ):
            raise InvalidCursorError("invalid cursor")
        return cls(aware_instant(owed), waits, changed, address)


def thread_address(unit: str, anchor: str) -> str:
    """The opaque address of the thread anchored at `anchor` in `unit`."""
    return encode_cursor({"u": unit, "a": anchor})


def parse_address(token: str) -> tuple[str, str] | None:
    """The unit and anchor an address holds, or None for one that does not parse."""
    try:
        data = decode_cursor(token)
    except InvalidCursorError:
        return None
    unit, anchor = data.get("u"), data.get("a")
    if set(data) != {"u", "a"} or not isinstance(unit, str) or not isinstance(anchor, str):
        return None
    if any(not part or part != part.strip() or "\x00" in part for part in (unit, anchor)):
        return None
    return unit, anchor


def _text(image: Mapping[str, Any] | None, key: str) -> str | None:
    value = (image or {}).get(key)
    return value if isinstance(value, str) else None
