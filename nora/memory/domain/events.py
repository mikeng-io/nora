"""An event: when and where what an intention is about takes place, only as Nora was told it
(docs/design/agenda/README.md «An event»)."""

from __future__ import annotations

import unicodedata
from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal, NotRequired, cast, get_args
from zoneinfo import ZoneInfo

from typing_extensions import TypedDict

from nora.domain.api import InvalidCursorError, decode_cursor, encode_cursor
from nora.domain.time_text import fold_time_text, read_time
from nora.memory.domain.operation_fields import InvalidFieldError
from nora.memory.domain.time_trigger import aware_instant

PartOfDay = Literal["morning", "afternoon", "evening", "night"]
#: How many places may still be open, and how long the name of one is.
MAX_PLACES = 8
PLACE_NAME_MAX = 120
#: What joins letters or pictures inside one word, and is never a sign of hidden text.
_JOINERS = frozenset("\u200c\u200d")


class _Said(TypedDict):
    places: NotRequired[list[str]]
    created_by: NotRequired[str]


class EventAtInput(_Said, closed=True):
    """The hour it begins was said; until only if its end was said too."""

    since: str
    until: NotRequired[str]


class EventOnInput(_Said, closed=True):
    """Only the day was said, and perhaps the part of it. Never make up an hour."""

    date: str
    part_of_day: NotRequired[PartOfDay]


class EventWhereInput(TypedDict, closed=True):
    """Only where was said, not when."""

    places: list[str]
    created_by: NotRequired[str]


EventInput = EventAtInput | EventOnInput | EventWhereInput
_KEYS = frozenset(EventAtInput.__annotations__) | frozenset(EventOnInput.__annotations__)


@dataclass(frozen=True, slots=True)
class EventPlace:
    """A place by the name it was given, and the saved place that is, when it is one; one a person
    saved for the unit has no circle."""

    name: str
    circle_id: str | None = None
    place_id: str | None = None
    #: Of a plan's own place: its town, whether a map was searched for the two, and the latitude
    #: and longitude of the one place that fits.
    town: str | None = None
    looked_up: bool = False
    point: tuple[float, float] | None = None
    #: The entities that a claim is linked to as this place, so that a revision which keeps the
    #: place keeps them, whatever they are called.
    entities: tuple[str, ...] = ()

    def to_json(self) -> dict[str, object]:
        held = {"name": self.name, "circle": self.circle_id, "place": self.place_id,
                "town": self.town, "looked_up": self.looked_up or None,
                "point": self.point and list(self.point), "entities": list(self.entities) or None}
        return {key: value for key, value in held.items() if value is not None}

    @classmethod
    def from_json(cls, held: Mapping[str, Any]) -> EventPlace:
        point = held.get("point")
        return cls(held["name"], held.get("circle"), held.get("place"), held.get("town"),
                   bool(held.get("looked_up")), point and (float(point[0]), float(point[1])),
                   tuple(held.get("entities") or ()))


def places_from_json(held: object) -> tuple[EventPlace, ...]:
    """The places a stored claim or event names. Raises ValueError for what cannot be read."""
    try:
        return tuple(EventPlace.from_json(place) for place in cast("list", held or ()))
    except (AttributeError, IndexError, KeyError, TypeError) as exc:
        raise ValueError("stored places cannot be read") from exc


@dataclass(frozen=True, slots=True)
class Event:
    """What was said of when and where; `zone` says where `day` is that day. Beside a day,
    `until` is the end of what goes on after it, or its closing hour."""

    since: datetime | None = None
    until: datetime | None = None
    day: date | None = None
    zone: str | None = None
    part_of_day: PartOfDay | None = None
    places: tuple[EventPlace, ...] = ()
    created_by: str | None = None
    #: Whether `day` is not when it takes place but the day it has to be done by.
    due: bool = False

    def span(self) -> tuple[datetime, datetime] | None:
        """When it begins and ends, alike without a known end; a day is the whole of it, an
        hour shorter or longer where the clocks change. None when no time was said; raises
        ValueError when it cannot be placed in time."""
        try:
            if self.since is not None:
                begins, ends = self.since, self.until or self.since
            elif self.day is not None and self.zone is not None:
                zone = ZoneInfo(self.zone)
                begins, ends = (datetime.combine(day, time.min, zone)
                                for day in (self.day, self.day + timedelta(days=1)))
                ends = self.until or ends
            else:
                return None
            for at in (begins, ends):
                at.astimezone(UTC)
        except (KeyError, OverflowError) as exc:
            raise ValueError("a stored event cannot be placed in time") from exc
        return begins, ends

    def days(self, zone: str) -> tuple[date, date] | None:
        """The first and the last day it takes place on; None without a place in time."""
        try:
            span = self.span()
            if span is None:
                return None
            begins, ends = (at.astimezone(ZoneInfo(zone)) for at in span)
        except (KeyError, OverflowError, ValueError):
            return None
        return begins.date(), max(begins, ends - timedelta(microseconds=1)).date()

    def lies_in(self, since: datetime | None, until: datetime | None) -> bool:
        """Whether any of it is from `since` on and before `until`; without a time, never."""
        span = self.span()
        if span is None:
            return False
        begins, ends = span
        return (since is None or ends > since or begins >= since) and (
            until is None or begins < until)

    def as_said(self) -> Event:
        """What was said of it, without what code added."""
        return replace(self, zone=None, created_by=None,
                       places=tuple(EventPlace(place.name) for place in self.places))

    def to_json(self) -> dict[str, object]:
        places = [place.to_json() for place in self.places]
        held: dict[str, object | None] = {
            "since": self.since and self.since.isoformat(),
            "until": self.until and self.until.isoformat(),
            "date": self.day and self.day.isoformat(), "zone": self.zone,
            "part_of_day": self.part_of_day, "places": places or None,
            "created_by": self.created_by,
        }
        return {key: value for key, value in held.items() if value is not None}

    @classmethod
    def from_json(cls, held: object) -> Event | None:
        """The event a stored intention carries; a row that holds none has none. Raises
        ValueError for one that cannot be read."""
        if held is None:
            return None
        if not isinstance(held, Mapping):
            raise ValueError("a stored event is an object")
        day = held.get("date")
        try:
            return cls(
                since=_stored_instant(held.get("since")), until=_stored_instant(held.get("until")),
                day=None if day is None else date.fromisoformat(day), zone=held.get("zone"),
                part_of_day=held.get("part_of_day"), created_by=held.get("created_by"),
                places=places_from_json(held.get("places")),
            )
        except (AttributeError, KeyError, TypeError) as exc:
            raise ValueError("a stored event cannot be read") from exc


def event_in_span(
    begins: datetime | None, ends: datetime | None, part: PartOfDay | None, zone: str,
    places: tuple[EventPlace, ...] = (),
) -> Event | None:
    """What a plan itself says of when and where it takes place; none while it says neither. A
    span from the first moment of a day tells the day and no hour, and an end in the last minute
    of the day it begins on tells none."""
    if begins is None:
        return Event(places=places) if places else None
    begins, ends = begins.astimezone(ZoneInfo(zone)), ends and ends.astimezone(ZoneInfo(zone))
    if ends is not None and (ends <= begins or _ends_with(begins.date(), ends)):
        ends = None
    if begins.time() != time.min:
        return Event(since=begins, until=ends, places=places)
    return Event(until=ends, day=begins.date(), zone=zone, part_of_day=part, places=places)


def matter_event(
    step: Event | None, own: Event | None, parts: Collection[Event], zone: str, *,
    noted: bool = False,
) -> Event | None:
    """When a matter takes place: as its next step or it itself says, else on the one day its open
    parts agree on, never at the hour of one. Its place is the step's, else its own. `noted`: its
    own time only says when it was told, and gives way to that day."""
    days = {told: held for told in (step, own, *parts) if told and (held := told.days(zone))}
    agreed = {days[part] for part in parts if part in days}
    better = noted and (step in days or len(agreed) == 1)
    when: Event | None
    said = [told for told in (step, None if better else own) if told in days]
    if not said and len(agreed) == 1:
        [(first, last)] = agreed
        when = Event(day=first, zone=zone, until=None if last == first else datetime.combine(
            last + timedelta(days=1), time.min, ZoneInfo(zone)))
    elif said:
        when = max((told for told in said if days[told] == days[said[0]]), key=lambda told: (
            told.since is not None, told.until is not None and told.since is None,
            told.part_of_day is not None))
    else:
        when = step or own
    if when is None:
        return None
    return replace(when, places=_where(step, own), created_by=step.created_by if step else None)


def _where(step: Event | None, own: Event | None) -> tuple[EventPlace, ...]:
    """The places a step says, each with what the matter's own place of that name knows."""
    held = own.places if own else ()
    known = {place.name.casefold(): place for place in held}
    return tuple(place if place.place_id else known.get(place.name.casefold(), place)
                 for place in step.places) if step and step.places else held


def _ends_with(day: date, at: datetime) -> bool:
    return at >= datetime.combine(day, time(23, 59), at.tzinfo) and at <= datetime.combine(
        day + timedelta(days=1), time.min, at.tzinfo)


@dataclass(frozen=True, slots=True)
class EventKey:
    """Where a thread stands among those with an event: when it begins, then its address."""

    begins: datetime
    address: str

    def sort(self) -> tuple[float, str]:
        return self.begins.timestamp(), self.address

    def cursor(self) -> str:
        return encode_cursor({"b": self.begins.isoformat(), "a": self.address})

    @classmethod
    def from_cursor(cls, token: str) -> EventKey:
        data = decode_cursor(token)
        begins, address = aware_instant(data.get("b")), data.get("a")
        if set(data) != {"b", "a"} or begins is None or not isinstance(address, str):
            raise InvalidCursorError("invalid cursor")
        return cls(begins, address)


@dataclass(frozen=True, slots=True)
class SetEvent:
    """What a proposal says of the event: this one from now on, or none."""

    event: Event | None


def parse_event(raw: object) -> SetEvent:
    """The event an operation gives, or the field the model needs to repair."""
    if raw is None:
        return SetEvent(None)
    if not isinstance(raw, Mapping):
        raise InvalidFieldError("event")
    unexpected = next((key for key in raw if key not in _KEYS), None)
    if unexpected is not None:
        raise InvalidFieldError(f"event.{unexpected}")
    since, until = _said_instant(raw, "since"), _said_instant(raw, "until")
    if until is not None and (since is None or until <= since):
        raise InvalidFieldError("event.until")
    day = _said_day(raw["date"]) if "date" in raw else None
    if "date" in raw and (day is None or since is not None or not _countable(day)):
        raise InvalidFieldError("event.date")
    part = raw.get("part_of_day")
    if "part_of_day" in raw and (day is None or part not in get_args(PartOfDay)):
        raise InvalidFieldError("event.part_of_day")
    event = Event(since, until, day, None, cast("PartOfDay | None", part), _said_places(raw),
                  _said_name(raw["created_by"], "created_by") if "created_by" in raw else None)
    if since is None and day is None and not event.places:
        raise InvalidFieldError("event")
    return SetEvent(event)


def _said_instant(raw: Mapping[str, object], field: str) -> datetime | None:
    if field not in raw:
        return None
    # A day alone has no hour, and none is made up for it: `date` holds it.
    at = None if _said_day(raw[field]) is not None else read_time(raw[field])
    if at is None or not _countable(at):
        raise InvalidFieldError(f"event.{field}")
    return at


def _countable(at: date) -> bool:
    """Whether the days around it can be counted, whatever the zone it is read in."""
    try:
        return at - timedelta(days=2) < at + timedelta(days=2)
    except OverflowError:
        return False


def _said_day(raw: object) -> date | None:
    try:
        return date.fromisoformat(fold_time_text(raw)) if isinstance(raw, str) else None
    except ValueError:
        return None


def _said_places(raw: Mapping[str, object]) -> tuple[EventPlace, ...]:
    names = raw.get("places", [])
    if not isinstance(names, list) or len(names) > MAX_PLACES:
        raise InvalidFieldError("event.places")
    return tuple(EventPlace(name) for name in dict.fromkeys(
        _said_name(name, "places") for name in names))


def _said_name(raw: object, field: str) -> str:
    """One line that shows all it holds: no control, line break or change of direction."""
    if not isinstance(raw, str) or not raw.strip() or len(raw) > PLACE_NAME_MAX or not all(
        char.isprintable() or char in _JOINERS or unicodedata.category(char) == "Zs"
        for char in raw
    ):
        raise InvalidFieldError(f"event.{field}")
    return raw.strip()


def _stored_instant(raw: object) -> datetime | None:
    if raw is None:
        return None
    at = datetime.fromisoformat(cast(str, raw))
    if at.utcoffset() is None:
        raise ValueError("a stored event names its instants with an offset")
    return at
