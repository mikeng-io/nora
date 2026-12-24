"""What every read of past days is asked with, and says of its answer."""

from __future__ import annotations

from datetime import date as calendar_date
from datetime import datetime
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, Field

from nora.domain.api import InvalidQueryError
from nora.location.domain.days import MAX_WINDOW, PastPerson, day_bounds
from nora.web.v1 import PersonRef

#: Years in which a day, its margins and any timezone can be counted.
_COUNTED = range(1971, 9999)
WINDOW = (
    " Ask for one calendar day with `date`, or for a window of at most 31 days with `since` and "
    "`until`; with none of them it is today. A day is one in the installation's timezone, whose "
    "offset every time in the answer carries. `person` keeps one person. Only somebody the "
    "signed-in person may see now and could see then, by the audience recorded for that time, is "
    "in it; somebody else, somebody who does not share now and nobody at all answer the same. A "
    "window of which nobody asked about can be told anything is `unavailable`, never an empty "
    "list: one before the audience was recorded, or from which positions are no longer kept. A "
    "list whose `complete` is false, an empty one too, lacks a part that could not be read, as "
    "where somebody's phone has had no signal since; ask with `person` to learn whose."
)


class DayParams(BaseModel):
    """`date`, one day in the installation's timezone, or `since` and `until`, at most 31 days
    apart; today with neither. `person` keeps one person by id."""

    date: calendar_date | None = None
    since: AwareDatetime | None = None
    until: AwareDatetime | None = None
    person: str | None = Field(None, min_length=1, max_length=128)

    def window(self, now: datetime, timezone: str) -> tuple[datetime, datetime]:
        if any(at is not None and at.year not in _COUNTED
               for at in (self.date, self.since, self.until)):
            raise InvalidQueryError("a time that no record can reach")
        if self.since is None and self.until is None:
            return day_bounds(self.date or now.astimezone(ZoneInfo(timezone)).date(), timezone)
        if self.date is not None or self.since is None or self.until is None or not (
            self.since < self.until and self.until - self.since <= MAX_WINDOW
        ):
            raise InvalidQueryError("a date, or a window that ends after it starts in 31 days")
        return self.since, self.until


def person_ref(person: PastPerson) -> PersonRef:
    return PersonRef(id=person.person_id, name=person.name)
