"""When and where the open intentions of a unit take place, for code's own schedules and checks:
nothing read here is shown to a member or a model."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.infra.sql.cognitive_graph_schema import INTENTION
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.memory.domain.events import Event

log = logging.getLogger("nora.memory.open_events")


@dataclass(frozen=True, slots=True)
class OpenEvent:
    """What one open intention is about, and when; `ends` is `begins` without a known end."""

    graph_id: str
    unit: str
    room: str | None
    event: Event
    begins: datetime
    ends: datetime

    @property
    def saved_places(self) -> frozenset[tuple[str, str]]:
        """Each by its circle, empty for one the unit saved itself, and its id."""
        return frozenset((place.circle_id or "", place.place_id) for place in self.event.places
                         if place.place_id is not None)

    def overlaps(self, other: OpenEvent) -> bool:
        return self.begins == other.begins or (
            self.begins < other.ends and other.begins < self.ends)


async def open_events(
    conn: AsyncConnection, *, units: Sequence[str] | None = None, person: str | None = None,
) -> tuple[OpenEvent, ...]:
    """The events with a time that open intentions hold: of `units`, or of every unit, and about
    `person`, or about anybody. One that cannot be read is left out."""
    i = INTENTION.c
    query = sa.select(i.id, i.unit, i.origin_room, i.event).where(
        i.state == "open", i.event.is_not(None), visible_to_reads(INTENTION),
    ).order_by(i.unit, i.id)
    if units is not None:
        query = query.where(i.unit.in_(units))
    if person is not None:
        query = query.where(person == sa.any_(i.identities))
    found = []
    for row in await conn.execute(query):
        try:
            event = Event.from_json(row.event)
            span = event.span() if event is not None else None
        except ValueError:
            log.warning("the event of %s cannot be read", row.id)
            continue
        if event is not None and span is not None:
            found.append(OpenEvent(row.id, row.unit, row.origin_room, event, *span))
    return tuple(found)


class EventsToday:
    """Whether anything planned for a person takes place on the day it is now in `timezone`."""

    def __init__(self, engine: AsyncEngine, timezone: str) -> None:
        self._engine = engine
        self._timezone = ZoneInfo(timezone)

    async def __call__(self, person: str, units: Sequence[str], now: datetime) -> bool:
        if not units:
            return False
        day = now.astimezone(self._timezone).date()
        since, until = (datetime.combine(at, time.min, self._timezone)
                        for at in (day, day + timedelta(days=1)))
        async with self._engine.connect() as conn:
            events = await open_events(conn, units=units, person=person)
        return any(held.event.lies_in(since, until) for held in events)
