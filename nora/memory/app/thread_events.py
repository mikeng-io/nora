"""When and where a thread takes place: as an intention holds it, or by the day of a plan."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from datetime import datetime, time
from typing import cast, get_args
from zoneinfo import ZoneInfo

from nora.memory.app.member_reads import Walk
from nora.memory.app.thread_shape import Shape
from nora.memory.domain.events import (
    Event,
    PartOfDay,
    event_in_span,
    matter_event,
    places_from_json,
)
from nora.memory.domain.matters import MATTERS, PLAN, stored_day
from nora.memory.domain.query_engine import GraphRow
from nora.memory.domain.threads import is_open, is_past, said_at
from nora.memory.domain.time_trigger import aware_instant

log = logging.getLogger("nora.memory.threads")


def held_event(row: GraphRow, walk: Walk, zone: ZoneInfo) -> Event | None:
    """What this row itself says of when and where: an intention's event, a plan's own span,
    or the day a matter has to be done by."""
    image = row.image or {}
    if row.kind == "claim":
        begins, ends = span(row)
        part, due = image.get("part_of_day"), stored_day(image.get("due"))
        places = places_from_json(image.get("places"))
        if image.get("sort") in MATTERS and due is not None and (
                image.get("sort") != PLAN or begins is None or _only_noted(row, zone)):
            return Event(day=due, zone=zone.key, places=places, due=True)
        return event_in_span(
            begins, ends, cast("PartOfDay", part) if part in get_args(PartOfDay) else None,
            zone.key, places,
        ) if image.get("sort") == PLAN else None
    if row.kind != "intention":
        return None
    try:
        return Event.from_json(image.get("event"))
    except ValueError:
        log.warning("graph.threads: the event of %s cannot be read", row.graph_id)
        walk.complete = False
        return None


def span(row: GraphRow) -> tuple[datetime | None, datetime | None]:
    """The span a claim holds in; nothing of an intention."""
    image = (row.image or {}) if row.kind == "claim" else {}
    return aware_instant(image.get("valid_from")), aware_instant(image.get("valid_to"))


def _only_noted(row: GraphRow, zone: ZoneInfo) -> bool:
    """Whether a claim's span says only when it was noted: an hour gone by then, and no end."""
    # A day that somebody said, such as today, begins at its first moment and is no such hour.
    (begins, ends), told = span(row), said_at(row)
    return (begins is not None and ends is None and told is not None and begins <= told
            and begins.astimezone(zone).time() != time.min)


def lies_in(
    row: GraphRow, event: Event | None, walk: Walk, since: datetime | None,
    until: datetime | None,
) -> bool:
    """Whether what is told of the row lies in the span; without a place in time it is left out."""
    try:
        return event is not None and event.lies_in(since, until)
    except ValueError:
        log.warning("graph.threads: the event of %s has no place in time", row.graph_id)
        walk.complete = False
        return False


def event_of(
    anchor: GraphRow, steps: Iterable[GraphRow], parts: Iterable[GraphRow], walk: Walk,
    now: datetime, zone: ZoneInfo,
) -> Event | None:
    """When and where a thread takes place, by `matter_event`; an intention's own event is its
    own to say."""
    own = held_event(anchor, walk, zone)
    if anchor.kind == "intention":
        return own or next(filter(None, (held_event(step, walk, zone) for step in steps)), None)
    return matter_event(
        next(filter(None, (held_event(step, walk, zone) for step in steps)), None), own,
        [event for part in parts if is_open(part) and not is_past(part, (), now, zone)
         and not _only_noted(part, zone) and (event := held_event(part, walk, zone))
         and not event.due],
        zone.key, noted=_only_noted(anchor, zone) and not (own and own.due))


def each_once(
    events: Mapping[str, Event | None], rows: Iterable[GraphRow], shape: Shape, now: datetime,
) -> frozenset[str]:
    """Which of the rows are told of by themselves in what is coming: one matter is one event, so a
    step or a part of the same days is told with its matter, and so is one that says no day."""
    days = {key: event.days(shape.zone.key) for key, event in events.items() if event}
    return frozenset(row.graph_id for row in rows if not any(
        matter.graph_id in days and (
            days[matter.graph_id] == days.get(row.graph_id) or _only_noted(row, shape.zone))
        for matter in shape.inside(row, now)))
