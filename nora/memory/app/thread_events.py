"""When and where a thread takes place: as an intention holds it, or by the day of a plan."""

from __future__ import annotations

import logging
from collections.abc import Collection, Iterable
from dataclasses import replace
from datetime import datetime, timedelta
from typing import cast, get_args
from zoneinfo import ZoneInfo

from nora.domain.time_text import ZONE
from nora.memory.app.member_reads import Walk
from nora.memory.app.thread_shape import Shape
from nora.memory.domain.events import Event, PartOfDay, event_in_span
from nora.memory.domain.matters import PLAN
from nora.memory.domain.query_engine import GraphRow
from nora.memory.domain.time_trigger import aware_instant

log = logging.getLogger("nora.memory.threads")


def held_event(row: GraphRow, walk: Walk) -> Event | None:
    """What this row itself says of when and where: an intention's event, or a plan's own span."""
    image = row.image or {}
    if row.kind == "claim":
        begins, ends = span(row)
        part = image.get("part_of_day")
        return event_in_span(
            begins, ends, cast("PartOfDay", part) if part in get_args(PartOfDay) else None, ZONE,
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


def lies_in(
    row: GraphRow, walk: Walk, since: datetime | None, until: datetime | None,
) -> bool:
    """Whether its event lies in the span; one without a place in time is left out."""
    event = held_event(row, walk)
    try:
        return event is not None and event.lies_in(since, until)
    except ValueError:
        log.warning("graph.threads: the event of %s has no place in time", row.graph_id)
        walk.complete = False
        return False


def event_of(anchor: GraphRow, steps: Iterable[GraphRow], walk: Walk) -> Event | None:
    """When and where a matter takes place: as its first step with an event says, whose place
    stands also beside the plan's own day when it has no time."""
    own = held_event(anchor, walk)
    told = own if anchor.kind == "intention" else None
    for step in steps:
        told = told or held_event(step, walk)
    if told is None or own is None or told.since is not None or told.day is not None:
        return told or own
    return replace(own, places=told.places, created_by=told.created_by)


def each_once(rows: Collection[GraphRow], shape: Shape, walk: Walk) -> tuple[GraphRow, ...]:
    """What is coming without the plans told of already: by a step with the event, or by the plan
    of the same days that they hang under."""
    coming = {row.graph_id for row in rows}

    def told(row: GraphRow) -> bool:
        key = row.graph_id
        return any(step.graph_id in coming for step in shape.resting.get(key, ())) or any(
            plan.graph_id in coming and _days(plan, walk) == _days(row, walk)
            for plan in shape.above.get(key, ()))

    return tuple(row for row in rows if row.kind == "intention" or not told(row))


def _days(row: GraphRow, walk: Walk) -> tuple[object, object] | None:
    event = held_event(row, walk)
    held = event.span() if event else None
    if held is None:
        return None
    begins, ends = (at.astimezone(ZoneInfo(ZONE)) for at in held)
    return begins.date(), max(begins, ends - timedelta(microseconds=1)).date()
