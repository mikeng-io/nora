"""An invented story: its form, checked whole before anything of it is played.

A story is a directory. Only `story.yaml`, `events.jsonl`, `replies.yaml` where there is one and
the picture files the events name are opened here. What the directory holds for its readers, such
as which event belongs to which case, has no reader in this code.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import cached_property
from pathlib import Path
from typing import Any, Literal, TypeVar
from urllib.parse import urlsplit

import yaml

NORA = "nora"
ZONE = "Asia/Hong_Kong"
_OFFSET = timedelta(hours=8)
_INSTANT = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+08:00")
_KEY = re.compile(r"[a-z][a-z0-9_-]*")
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
#: A decision's key stands in case ids and evidence, where a word would tell what it is about.
_DECISION = re.compile(r"d[1-9]\d*")
_PNG = b"\x89PNG\r\n\x1a\n"
PLATFORMS = frozenset({"signal", "whatsapp", "discord"})
#: The kind of identifier an account id is, by its form, on each platform a person can be on.
_ACCOUNTS: Mapping[str, tuple[tuple[str, re.Pattern[str]], ...]] = {
    "signal": (("phone", re.compile(r"\+\d{6,15}")),
               ("uuid", re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}"))),
    "whatsapp": (("phone", re.compile(r"\+\d{6,15}")), ("lid", re.compile(r"\d{6,20}"))),
    # An invented one may be a name; the number Discord would give is then made of it.
    "discord": (("user_id", re.compile(r"\d{17,20}|[a-z0-9_.]{2,32}")),),
    "instagram": (("igid", re.compile(r"\d{6,20}")),),
}
_FIELDS = ("id", "at", "type", "who", "room", "text", "quotes", "mentions", "link", "picture",
           "place", "until", "voice")
_SAID = ("text", "quotes", "mentions", "link", "picture", "voice")
T = TypeVar("T")
Kind = Literal["message", "picture", "stay", "way", "offline"]


class StoryError(ValueError):
    """The story breaks its form; the message says where and how."""


@dataclass(frozen=True, slots=True)
class Person:
    key: str
    name: str
    accounts: Mapping[str, str]
    member: bool
    shares_location: bool


@dataclass(frozen=True, slots=True)
class Room:
    key: str
    platform: str
    direct: bool
    title: str
    people: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Decision:
    key: str
    live_until: datetime
    watch_until: datetime


@dataclass(frozen=True, slots=True)
class Place:
    name: str
    district: str
    lat: float
    lng: float


@dataclass(frozen=True, slots=True)
class Event:
    """One thing somebody does. `at` is as written; `stamp_ms` tells apart two in one second."""

    id: str
    at: datetime
    kind: Kind
    who: str
    stamp_ms: int
    room: str | None = None
    text: str = ""
    quotes: str | None = None
    mentions: tuple[str, ...] = ()
    link: tuple[str, str] | None = None
    description: str | None = None
    #: The bytes of the story's own file.
    file: bytes | None = field(default=None, repr=False)
    voice: str | None = None
    #: One place of a stay, both ends of a way, none of an offline span.
    places: tuple[Place, ...] = ()
    until: datetime | None = None

    @property
    def said(self) -> bool:
        return self.kind in ("message", "picture")


@dataclass(frozen=True, slots=True)
class Reply:
    """What somebody says when Nora has written of something in a room, once in a life."""

    id: str
    room: str
    who: str
    after_ms: int
    text: str
    #: Nora's message holds at least one of each group; small letters.
    words: tuple[tuple[str, ...], ...]
    #: When Nora's message was written, not when it is answered: from the first, before the second.
    since: datetime | None = None
    until: datetime | None = None

    def answers(self, text: str, at_ms: int) -> bool:
        said = text.casefold()
        return ((self.since is None or at_ms >= self.since.timestamp() * 1000)
                and (self.until is None or at_ms < self.until.timestamp() * 1000)
                and all(any(word in said for word in group) for group in self.words))


@dataclass(frozen=True)
class Story:
    directory: Path
    name: str
    starts: datetime
    ends: datetime
    people: Mapping[str, Person]
    rooms: Mapping[str, Room]
    decisions: Mapping[str, Decision]
    events: tuple[Event, ...]
    replies: tuple[Reply, ...] = ()
    #: What the outside world answers, as its file says it; empty where there is none.
    outside: bytes = field(default=b"", repr=False)
    #: Over every byte that is played. Each was read once, and is played from here.
    digest: str = field(default="")

    @cached_property
    def said(self) -> tuple[Event, ...]:
        return tuple(event for event in self.events if event.said)

    @cached_property
    def spans(self) -> tuple[Event, ...]:
        """Where people were, and when their phones were away."""
        return tuple(event for event in self.events if not event.said)

    @cached_property
    def by_id(self) -> Mapping[str, Event]:
        return {event.id: event for event in self.events}

    @property
    def sharing(self) -> tuple[Person, ...]:
        return tuple(person for person in self.people.values() if person.shares_location)


def given(value: T | None) -> T:
    """What this kind of event always has; the form was checked when the story was read."""
    if value is None:
        raise StoryError("an event lacks what its kind has")
    return value


def _need(held: bool, where: str, why: str) -> None:
    if not held:
        raise StoryError(f"{where}: {why}")


def _table(value: Any, keys: tuple[str, ...], where: str) -> dict[str, Any]:
    _need(isinstance(value, dict), where, "must be a mapping")
    missing, more = set(keys) - value.keys(), value.keys() - set(keys)
    _need(not missing, where, f"lacks {', '.join(sorted(map(str, missing)))}")
    _need(not more, where, f"has the unknown {', '.join(sorted(map(str, more)))}")
    return value


def _named(value: Any, where: str) -> dict[str, Any]:
    _need(isinstance(value, dict) and bool(value), where, "must name at least one")
    for key in value:
        _need(isinstance(key, str) and bool(_KEY.fullmatch(key)), where,
              f"{key!r} is no key: small letters, digits, - and _")
        _need(key != NORA, where, "Nora is no key of a story")
    return value


def _text(value: Any, where: str) -> str:
    _need(isinstance(value, str) and bool(value.strip()), where, "must be words")
    return str(value)


def _yes_or_no(value: Any, where: str) -> bool:
    _need(isinstance(value, bool), where, "must be true or false")
    return bool(value)


def _instant(value: Any, where: str) -> datetime:
    # YAML reads a time without quotes itself.
    if isinstance(value, datetime):
        _need(value.utcoffset() == _OFFSET and not value.microsecond, where,
              "must be a time with seconds and +08:00")
        return value
    _need(isinstance(value, str) and bool(_INSTANT.fullmatch(value)), where,
          "must be a time with seconds and +08:00")
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        raise StoryError(f"{where}: {value} is no time") from None


def account_kind(platform: str, value: str) -> str | None:
    """What kind of identifier the account id is on its platform; None where it is none."""
    return next((kind for kind, form in _ACCOUNTS.get(platform, ()) if form.fullmatch(value)), None)


def _people(raw: Any) -> dict[str, Person]:
    people: dict[str, Person] = {}
    held: dict[tuple[str, str], str] = {}
    for key, value in _named(raw, "people").items():
        where = f"people.{key}"
        row = _table(value, ("name", "accounts", "member", "shares_location", "about"), where)
        _text(row["about"], f"{where}.about")
        accounts = row["accounts"]
        _need(isinstance(accounts, dict), f"{where}.accounts", "must be a mapping")
        for platform, account in accounts.items():
            _need(platform in _ACCOUNTS, f"{where}.accounts", f"unknown platform {platform!r}")
            _need(isinstance(account, str) and account_kind(platform, account) is not None,
                  f"{where}.accounts.{platform}", "is no account id of that platform")
            other = held.setdefault((platform, account), key)
            _need(other == key, f"{where}.accounts.{platform}", f"is {other}'s account too")
        people[key] = Person(
            key, _text(row["name"], f"{where}.name"), dict(accounts),
            _yes_or_no(row["member"], f"{where}.member"),
            _yes_or_no(row["shares_location"], f"{where}.shares_location"))
    _need(any(person.member for person in people.values()), "people", "nobody is a member")
    return people


def _rooms(raw: Any, people: Mapping[str, Person]) -> dict[str, Room]:
    rooms: dict[str, Room] = {}
    for key, value in _named(raw, "rooms").items():
        where = f"rooms.{key}"
        row = _table(value, ("platform", "kind", "title", "people"), where)
        _need(row["platform"] in PLATFORMS, f"{where}.platform",
              f"must be one of {', '.join(sorted(PLATFORMS))}")
        _need(row["kind"] in ("group", "direct"), f"{where}.kind", "must be group or direct")
        there = row["people"]
        _need(isinstance(there, list) and bool(there) and len(set(map(str, there))) == len(there),
              f"{where}.people", "must be a list of different people")
        for who in there:
            _need(who in people, f"{where}.people", f"{who!r} is not among the people")
            _need(row["platform"] in people[who].accounts, f"{where}.people",
                  f"{who} has no {row['platform']} account")
        direct = row["kind"] == "direct"
        _need(not direct or len(there) == 1, f"{where}.people",
              "a direct room is one person's with Nora")
        rooms[key] = Room(key, row["platform"], direct, _text(row["title"], f"{where}.title"),
                          tuple(there))
    titles = [room.title.casefold() for room in rooms.values() if not room.direct]
    _need(len(set(titles)) == len(titles), "rooms", "two groups have one title")
    alone = [room.people[0] for room in rooms.values() if room.direct]
    _need(len(set(alone)) == len(alone), "rooms", "one person has two direct rooms")
    _need(any(not room.direct for room in rooms.values()) or len(rooms) == 1, "rooms",
          "without a group there is one direct room")
    return rooms


def _decisions(raw: Any, starts: datetime, ends: datetime) -> dict[str, Decision]:
    decisions = {}
    for key, value in _named(raw, "decisions").items():
        where = f"decisions.{key}"
        _need(bool(_DECISION.fullmatch(key)), where, "must be named d1, d2 and so on")
        row = _table(value, ("case", "live_until", "watch_until"), where)
        _text(row["case"], f"{where}.case")
        live = _instant(row["live_until"], f"{where}.live_until")
        watch = _instant(row["watch_until"], f"{where}.watch_until")
        _need(starts < live < watch <= ends, where,
              "must be starts < live_until < watch_until <= ends")
        decisions[key] = Decision(key, live, watch)
    return decisions


def _place(value: Any, where: str) -> Place:
    row = _table(value, ("name", "district", "lat", "lng"), where)
    for axis, bound in (("lat", 90), ("lng", 180)):
        _need(type(row[axis]) in (int, float) and -bound <= row[axis] <= bound,
              f"{where}.{axis}", "is no coordinate")
    return Place(_text(row["name"], f"{where}.name"), _text(row["district"], f"{where}.district"),
                 float(row["lat"]), float(row["lng"]))


def _link(value: Any, where: str) -> tuple[str, str]:
    row = _table(value, ("url", "title"), where)
    url = _text(row["url"], f"{where}.url")
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    _need(parts.scheme in ("http", "https") and (
        host == "example.com" or host.endswith((".example.com", ".example"))), f"{where}.url",
        "must be under example.com or an invented domain ending in .example")
    return url, _text(row["title"], f"{where}.title")


def _picture(value: Any, event: str, directory: Path, where: str) -> tuple[str, bytes | None]:
    row = _table(value, ("description", "file"), where)
    description = _text(row["description"], f"{where}.description")
    if row["file"] is None:
        return description, None
    _need(row["file"] == f"images/{event}.png", f"{where}.file",
          f"must be images/{event}.png or null")
    path = directory / "images" / f"{event}.png"
    data = path.read_bytes() if path.is_file() and not path.is_symlink() else b""
    _need(data[:8] == _PNG, f"{where}.file", "is no PNG file in the story")
    return description, data


class _Events:
    """Reads the events in their order; each may point only at what came before it."""

    def __init__(
        self, directory: Path, people: Mapping[str, Person], rooms: Mapping[str, Room],
        ends: datetime,
    ) -> None:
        self._directory, self._people, self._rooms, self._ends = directory, people, rooms, ends
        self._read: dict[str, Event] = {}
        self._stamps: set[tuple[str, int]] = set()
        #: Until when each person is somewhere, and is offline.
        self._busy: dict[tuple[str, bool], datetime] = {}
        self._last: datetime | None = None

    def read(self, lines: list[str]) -> tuple[Event, ...]:
        for number, line in enumerate(lines, 1):
            where = f"events.jsonl line {number}"
            try:
                raw = json.loads(line)
            except ValueError:
                raise StoryError(f"{where}: is not one JSON object") from None
            row = _table(raw, _FIELDS, where)
            event = self._event(row, f"{where} ({row['id']})")
            self._read[event.id] = event
        events = tuple(self._read.values())
        _need(any(event.said for event in events), "events.jsonl", "nobody says a word")
        return events

    def _event(self, row: dict[str, Any], where: str) -> Event:
        identifier = row["id"]
        _need(isinstance(identifier, str) and bool(_ID.fullmatch(identifier)), where,
              "id must be letters, digits, - and _")
        _need(identifier not in self._read, where, "the id is used twice")
        at = _instant(row["at"], f"{where}.at")
        _need(self._last is None or at >= self._last, where, "is earlier than the event before it")
        _need(at <= self._ends, where, "is after the story ends")
        self._last = at
        _need(row["who"] != NORA, where, "Nora's own lines are not events")
        _need(isinstance(row["who"], str) and row["who"] in self._people, where,
              f"{row['who']!r} is not among the people")
        event = Event(identifier, at, row["type"], row["who"], int(at.timestamp() * 1000))
        if row["type"] in ("message", "picture"):
            return self._spoken(event, row, where)
        _need(row["type"] in ("stay", "way", "offline"), where, f"unknown type {row['type']!r}")
        return self._somewhere(event, row, where)

    def _spoken(self, event: Event, row: dict[str, Any], where: str) -> Event:
        _need(row["place"] is None and row["until"] is None, where,
              "place and until belong to a stay, a way or an offline span")
        room = self._rooms.get(row["room"]) if isinstance(row["room"], str) else None
        if room is None:
            raise StoryError(f"{where}: {row['room']!r} is not among the rooms")
        _need(event.who in room.people, where, f"{event.who} is not in {room.key}")
        if row["voice"] is not None:
            _text(row["voice"], f"{where}.voice")
        if row["text"] is not None and not (event.kind == "picture" and row["text"] == ""):
            _text(row["text"], f"{where}.text")
        description, file = None, None
        if event.kind == "picture":
            _need(row["voice"] is None, where, "a picture has no voice")
            description, file = _picture(
                row["picture"], event.id, self._directory, f"{where}.picture")
        else:
            _need(row["picture"] is None, where, "only a picture has a picture")
            _need(any(row[name] is not None for name in ("text", "voice", "link")), where,
                  "says nothing")
        # Two messages of one second in one room would answer to one time.
        stamp = event.stamp_ms
        while (room.key, stamp) in self._stamps:
            stamp += 1
        self._stamps.add((room.key, stamp))
        return replace(
            event, stamp_ms=stamp, room=room.key, text=row["text"] or "", voice=row["voice"],
            quotes=self._quoted(row["quotes"], room.key, where),
            mentions=self._mentioned(row["mentions"], room, where),
            link=None if row["link"] is None else _link(row["link"], f"{where}.link"),
            description=description, file=file)

    def _quoted(self, value: Any, room: str, where: str) -> str | None:
        if value is None:
            return None
        quoted = self._read.get(value) if isinstance(value, str) else None
        if quoted is None or not quoted.said:
            raise StoryError(f"{where}.quotes: {value!r} is no earlier message or picture")
        _need(quoted.room == room, f"{where}.quotes", f"{value} was said in another room")
        _need(not self._rooms[room].direct, f"{where}.quotes",
              "in a direct room only what Nora said can be quoted")
        return quoted.id

    @staticmethod
    def _mentioned(value: Any, room: Room, where: str) -> tuple[str, ...]:
        if value is None:
            return ()
        _need(isinstance(value, list), f"{where}.mentions", "must be a list or null")
        for who in value:
            _need(who == NORA or who in room.people, f"{where}.mentions",
                  f"{who!r} is not in the room")
        return tuple(dict.fromkeys(value))

    def _somewhere(self, event: Event, row: dict[str, Any], where: str) -> Event:
        _need(row["room"] is None and all(row[name] is None for name in _SAID), where,
              "a stay, a way and an offline span have no room and say nothing")
        _need(self._people[event.who].shares_location, where,
              f"{event.who} does not share a location")
        until = _instant(row["until"], f"{where}.until")
        _need(until > event.at, f"{where}.until", "must be after its start")
        offline = event.kind == "offline"
        busy = self._busy.get((event.who, offline))
        _need(busy is None or event.at >= busy, where,
              f"{event.who} is still {'offline' if offline else 'somewhere else'}")
        self._busy[event.who, offline] = until
        places: tuple[Place, ...] = ()
        if offline:
            _need(row["place"] is None, where, "an offline span has no place")
        elif event.kind == "stay":
            places = (_place(row["place"], f"{where}.place"),)
        else:
            ends = _table(row["place"], ("from", "to"), f"{where}.place")
            places = tuple(_place(ends[end], f"{where}.place.{end}") for end in ("from", "to"))
        return replace(event, places=places, until=until)


def _reply(raw: Any, where: str, rooms: Mapping[str, Room]) -> Reply:
    _need(isinstance(raw, dict), where, "must be a mapping")
    row = _table({"from": None, "until": None} | raw, (
        "id", "room", "words", "who", "after_minutes", "text", "from", "until"), where)
    _need(isinstance(row["id"], str) and bool(_ID.fullmatch(row["id"])), where,
          "id must be letters, digits, - and _")
    where = f"{where} ({row['id']})"
    room = rooms.get(row["room"]) if isinstance(row["room"], str) else None
    if room is None:
        raise StoryError(f"{where}: {row['room']!r} is not among the rooms")
    _need(row["who"] in room.people, where, f"{row['who']!r} is not in {room.key}")
    _need(type(row["after_minutes"]) is int and row["after_minutes"] > 0,
          f"{where}.after_minutes", "must be a whole number of minutes, at least 1")
    groups = row["words"]
    _need(isinstance(groups, list) and bool(groups)
          and all(isinstance(group, list) and group for group in groups), f"{where}.words",
          "must be one or more groups, each a list of words")
    since, until = (None if row[key] is None else _instant(row[key], f"{where}.{key}")
                    for key in ("from", "until"))
    _need(since is None or until is None or since < until, f"{where}.until", "must be after from")
    return Reply(
        row["id"], room.key, row["who"], row["after_minutes"] * 60_000,
        _text(row["text"], f"{where}.text"),
        tuple(tuple(_text(word, f"{where}.words").casefold() for word in group)
              for group in groups), since, until)


def _replies(
    raw: bytes, rooms: Mapping[str, Room], events: tuple[Event, ...],
) -> tuple[Reply, ...]:
    try:
        rows = yaml.safe_load(raw)
    except yaml.YAMLError:
        raise StoryError("replies.yaml cannot be read as text") from None
    _need(isinstance(rows, list) and bool(rows), "replies.yaml", "must be a list of replies")
    replies = tuple(_reply(row, f"replies.yaml entry {number}", rooms)
                    for number, row in enumerate(rows, 1))
    taken = {event.id for event in events}
    for reply in replies:
        _need(reply.id not in taken, f"replies.yaml ({reply.id})", "the id is used twice")
        taken.add(reply.id)
    return replies


def _played(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError:
        raise StoryError(f"{path.name}: missing or unreadable") from None


def load_story(
    directory: Path, *, outside: Callable[[Path], bytes] | None = None,
) -> Story:
    """Read and check a story whole; `outside` gives the bytes of its outside world."""
    directory = directory.expanduser().resolve()
    head, lines = _played(directory / "story.yaml"), _played(directory / "events.jsonl")
    try:
        document = yaml.safe_load(head)
        text = lines.decode("utf-8")
    except (yaml.YAMLError, UnicodeDecodeError):
        raise StoryError("story.yaml or events.jsonl cannot be read as text") from None
    row = _table(document, ("name", "timezone", "starts", "ends", "people", "rooms", "decisions"),
                 "story.yaml")
    name = _text(row["name"], "name")
    _need(bool(_KEY.fullmatch(name)), "name", "must be small letters, digits, - and _")
    _need(row["timezone"] == ZONE, "timezone", f"must be {ZONE}")
    starts, ends = _instant(row["starts"], "starts"), _instant(row["ends"], "ends")
    _need(starts < ends, "ends", "must be after starts")
    _need(ends <= datetime.now(UTC), "ends", "is in the future; a story is over when it is played")
    people = _people(row["people"])
    rooms = _rooms(row["rooms"], people)
    decisions = _decisions(row["decisions"], starts, ends)
    events = _Events(directory, people, rooms, ends).read(text.splitlines())
    digest = hashlib.sha256()
    answers = outside(directory) if outside is not None else b""
    path = directory / "replies.yaml"
    replied = (_played(path),) if path.exists() else ()
    for part in (head, lines, *(event.file for event in events if event.file), answers, *replied):
        digest.update(hashlib.sha256(part).digest())
    return Story(directory, name, starts, ends, people, rooms, decisions, events,
                 _replies(*replied, rooms, events) if replied else (), answers,
                 digest.hexdigest())
