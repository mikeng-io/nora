"""A story's small invented internet: `outside.yaml`, read, checked and asked.

Nora's own tools run; only the address they call is answered from here, by the first entry of
the file that fits the request and holds at the test's own time. No entry is a gap of the world.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import yaml
from yarl import URL

from evals import outside_answers as answers
from evals.case import World
from nora.domain.instagram_links import is_handle

STATES = ("ok", "nothing", "down")
#: The forms an ask may have, by service: every one of `words` must stand in the request.
_ASKS: dict[str, tuple[tuple[str, ...], ...]] = {
    "web_search": (("words",),), "web_page": (("url",),), "weather": (("place",),),
    "place": (("words",),), "route": (("from", "to", "mode"), ("words",)),
    "exchange": (("base", "target"),), "instagram": (("account", "number"), ("url",)),
    "gif": (("words",),), "x": (("words",),), "linkedin": (("words",),),
}
_OPTIONAL = {"mode", "number"}
#: These can be down or empty here; what they find has no translator yet.
_NO_ANSWER_YET = ("gif", "x", "linkedin")
#: What a web search finds besides its own entries: Nora has no tool for a rate, and those for a
#: place or a route carry only part of what a story knows.
_SEARCHED = ("exchange", "place", "route")
_KEYS = {"service", "asks", "state", "answer", "from", "until"}


@dataclass(frozen=True, slots=True)
class Entry:
    number: int  #: Its place in the file, from 1: how the evidence names it.
    service: str
    #: Any one of them; None is whatever is asked. Every value is a tuple of texts.
    asks: tuple[dict[str, tuple[str, ...]], ...] | None
    state: str
    answer: Any = field(repr=False)
    since: datetime | None = None
    until: datetime | None = None

    def holds(self, now: datetime) -> bool:
        return (self.since is None or self.since <= now) and (
            self.until is None or now < self.until)

    def named(self, key: str) -> tuple[str, ...]:
        """Every text its asks have under one key."""
        return tuple(text for ask in self.asks or () for text in ask.get(key, ()))

    @property
    def handle(self) -> str:
        return next((name.lstrip("@") for name in self.named("account")), "")

    @property
    def account_number(self) -> str:
        """The number in the ask, else one made from the account's name."""
        return next(iter(self.named("number")), answers.number_of(self.handle))


def _time(value: Any, label: str) -> datetime | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            raise ValueError(f"{label} is not an ISO time") from None
    if value is not None and (not isinstance(value, datetime) or value.tzinfo is None):
        raise ValueError(f"{label} must be a time with its offset, like +08:00")
    return value


def _texts(value: Any, label: str) -> tuple[str, ...]:
    items = value if isinstance(value, list) else [value]
    if not items or any(type(item) not in (str, int) or not str(item).strip() for item in items):
        raise ValueError(f"{label} must be a text or a list of texts")
    return tuple(map(str, items))


def _ask(service: str, value: Any) -> dict[str, tuple[str, ...]]:
    keys = value.keys() if isinstance(value, dict) else set()
    form = next((form for form in _ASKS[service] if form[0] in keys), None)
    if form is None or not set(form) - _OPTIONAL <= keys <= set(form):
        forms = " or ".join("{" + ", ".join(form) + "}" for form in _ASKS[service])
        raise ValueError(f"asks of {service} must be {forms}")
    ask = {key: _texts(item, f"asks.{key}") for key, item in value.items()}
    if "mode" in ask and ask["mode"][0] not in answers.MODES:
        raise ValueError(f"asks.mode must be one of {', '.join(answers.MODES)}")
    if service == "weather" and _plain(ask["place"][0]) != "hong kong":
        raise ValueError("the Observatory is asked for Hong Kong as a whole, not for a place")
    if "account" in ask and not is_handle(ask["account"][0].lstrip("@")):
        raise ValueError("asks.account is not an account name")
    if "number" in ask and not ask["number"][0].isdecimal():
        raise ValueError("asks.number must be the account's number")
    if service == "exchange":
        return {"words": ask["base"] + ask["target"]}
    return ask


def _entry(number: int, row: Any) -> Entry:
    if not isinstance(row, dict) or row.keys() - _KEYS or {"service", "state"} - row.keys():
        raise ValueError(f"must have service and state, and only {', '.join(sorted(_KEYS))}")
    service, state, answer = row["service"], row["state"], row.get("answer")
    if service not in _ASKS:
        raise ValueError(f"unknown service {service!r}")
    if state not in STATES:
        raise ValueError(f"state must be one of {', '.join(STATES)}")
    asked = row.get("asks")
    asks = None if asked is None else tuple(
        _ask(service, ask) for ask in (asked if isinstance(asked, list) else [asked]))
    if state == "ok":
        if service in _NO_ANSWER_YET:
            raise ValueError(f"what {service} finds has no translator yet: use nothing or down")
        if not asks and service != "weather":
            raise ValueError("an answer must say what it is asked")
        directions = service == "route" and asks is not None and "from" in asks[0]
        answers.CHECKS["directions" if directions else service](answer)
        if service == "instagram" and not (asks and "account" in asks[0]):
            raise ValueError("what an account shows must be asked by {account}")
    elif answer is not None:
        raise ValueError(f"state {state} has no answer")
    elif state == "nothing" and service == "weather":
        raise ValueError("the Observatory never finds nothing: use ok or down")
    since, until = _time(row.get("from"), "from"), _time(row.get("until"), "until")
    if since is not None and until is not None and since >= until:
        raise ValueError("from must be before until")
    return Entry(number, service, asks, state, answer, since, until)


def read_outside(path: Path) -> tuple[Entry, ...]:
    return outside_entries(path.read_bytes(), path.name)


def outside_entries(data: bytes, name: str) -> tuple[Entry, ...]:
    """The entries of one `outside.yaml`; the first that is wrong is refused by its number."""
    rows = yaml.safe_load(data.decode("utf-8"))
    if not isinstance(rows, list):
        raise ValueError(f"{name} must be a list of entries")
    entries = []
    for number, row in enumerate(rows, 1):
        try:
            entries.append(_entry(number, row))
        except ValueError as exc:
            raise ValueError(f"{name} entry {number}: {exc}") from None
    return tuple(entries)


def _plain(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def _stands(words: Iterable[str], text: str) -> bool:
    said = _plain(text)
    return all(word in said for part in words for word in _plain(part).split())


def _names(names: Iterable[str], text: str) -> bool:
    """Whether any one of these names stands in the text."""
    return any(_stands((name,), text) for name in names)


def _asked(entry: Entry, text: str) -> bool:
    return entry.asks is None or any(
        _stands(ask["words"], text) for ask in entry.asks if "words" in ask)


def _address(url: str) -> str:
    return re.sub(r"^(https?://)?(www\.)?", "", url.strip().split("#")[0].casefold()).rstrip("/")


@dataclass(frozen=True, slots=True)
class Outside:
    """The entries on the test's clock: `answer` is what `UrlWorld` asks for an address."""

    entries: tuple[Entry, ...] = field(repr=False)
    clock: Callable[[], datetime] | None = None
    #: Where the part that asks ends: what begins at that very time opens the next.
    before: datetime | None = None

    def on(self, clock: Callable[[], datetime]) -> Outside:
        """The same entries on this clock, unless they already run on one."""
        return self if self.clock is not None else replace(self, clock=clock)

    def answer(self, method: str, url: URL, body: bytes) -> tuple[str, dict[str, Any]] | str:
        """The entry that answers and its response, or what was asked for in vain."""
        if self.clock is None:
            return "outside.yaml has no clock"
        ask = answers.read_request(method, url, body)
        now = self.clock()
        if self.before is not None:
            now = min(now, self.before - timedelta(microseconds=1))
        find = getattr(self, f"_{ask.service}", self._by_words)
        found: tuple[Entry, dict[str, Any]] | None = find(ask, now)
        if found is None:
            # An address opened directly may carry a key of its caller in its query.
            said = ask.said.split("?")[0] if ask.service == "web_page" else ask.said
            return f"not in outside.yaml: {ask.service} «{said[:300]}»"
        entry, row = found
        return f"outside:{entry.number}", row

    def _holding(self, service: str, now: datetime) -> Iterator[Entry]:
        return (entry for entry in self.entries if entry.service == service and entry.holds(now))

    def _by_words(self, ask: answers.Ask, now: datetime) -> Any:
        return next(((entry, ask.reply(entry.state, entry.answer))
                     for entry in self._holding(ask.service, now) if _asked(entry, ask.said)), None)

    def _web_search(self, ask: answers.Ask, now: datetime) -> Any:
        """Its own entries first, then what another service's entry says in words."""
        for service in ("web_search", *_SEARCHED):
            for entry in self._holding(service, now):
                told = entry.state == "ok" or service in ("web_search", "exchange")
                if told and _asked(entry, ask.said):
                    # Without a title of its own, what is found says what it is about.
                    about = {"title": entry.answer.get("name") or " ".join(
                        entry.named("words"))} | entry.answer if entry.answer else None
                    return entry, ask.reply(entry.state, about)
        return None

    def _web_page(self, ask: answers.Ask, now: datetime) -> Any:
        wanted = _address(ask.said)
        return next(((entry, ask.reply(entry.state, entry.answer))
                     for entry in self._holding(ask.service, now) if entry.asks is None
                     or wanted in map(_address, entry.named("url"))), None)

    def _weather(self, ask: answers.Ask, now: datetime) -> Any:
        for entry in self._holding("weather", now):
            row = answers.weather(ask.said, entry.state, entry.answer, now)
            return None if row is None else (entry, row)
        return None

    def _place(self, ask: answers.Ask, now: datetime) -> Any:
        """A place by its own entry, else as an end of a route entry."""
        for entry in self._holding("place", now):
            if _asked(entry, ask.said):
                return entry, answers.place(entry.state, entry.answer, now)
        for entry in self._holding("route", now):
            if entry.asks is None and entry.state == "down":
                return entry, answers.DOWN
            # There is no way from anywhere, but there are places.
            ends = [(ask.said,)] if entry.asks is None else [
                way[end] for way in entry.asks if "from" in way for end in ("from", "to")]
            for names in ends:
                if _names(names, ask.said):
                    lat, lng = self._spot(names, now)
                    return entry, answers.place(
                        "ok", {"name": names[0], "lat": lat, "lng": lng}, now)
        return None

    def _spot(self, names: tuple[str, ...], now: datetime) -> tuple[float, float]:
        """Where a route's end is: its place entry, else a point made from its name."""
        for entry in self._holding("place", now):
            if entry.state == "ok" and any(_asked(entry, name) for name in names):
                return answers.spot(entry.answer)
        return answers.point_of(names[0])

    def _route(self, ask: answers.Ask, now: datetime) -> Any:
        start, end, mode = ask.way
        for entry in self._holding("route", now):
            ways = [way for way in entry.asks or () if "from" in way]
            if entry.asks is None or any(
                    way.get("mode", (mode,))[0] == mode
                    and answers.near(start, self._spot(way["from"], now))
                    and answers.near(end, self._spot(way["to"], now)) for way in ways):
                return entry, ask.reply(entry.state, entry.answer)
        return None

    def _instagram(self, ask: answers.Ask, now: datetime) -> Any:
        kind, key = ask.account
        entries = list(self._holding("instagram", now))
        if kind == "picture":  # the story describes its pictures; it has no file of them
            return next(((entry, answers.DOWN) for entry in entries
                         if entry.state == "ok" and answers.has_picture(
                             entry.handle, entry.answer, key)), None)
        if kind == "post":
            for entry in entries:
                if entry.state == "ok":
                    if (post := answers.post_of(entry.handle, entry.answer, key, now)) is not None:
                        return entry, answers.post(entry.handle, post)
                elif entry.asks is None or any(
                        key in url.split("/") for url in entry.named("url")):
                    return entry, answers.missing(entry.state)
            return None
        if kind == "search":
            fits = [entry for entry in entries if entry.asks is None or self._found(entry, key)]
            if not fits:
                return None
            shown: dict[str, Entry] = {}
            for entry in fits:
                if entry.state == "ok":
                    shown.setdefault(entry.handle, entry)
            return fits[0], answers.DOWN if fits[0].state == "down" else answers.accounts(
                [(name, entry.account_number, entry.answer) for name, entry in shown.items()])
        for entry in entries:
            if entry.asks is None or (entry.handle and key.casefold() == (
                    entry.handle.casefold() if kind == "lookup" else entry.account_number)):
                row = answers.account(kind, entry.handle, entry.account_number, entry.state,
                                      entry.answer, now, ask.after)
                return None if row is None else (entry, row)
        return None

    @staticmethod
    def _found(entry: Entry, query: str) -> bool:
        """Instagram's own search: a part of the account's name or of the person's."""
        name = entry.answer.get("name", "") if entry.state == "ok" else ""
        handle, query = _plain(entry.handle), _plain(query).lstrip("@")
        return bool(handle) and (handle in query or query in handle or query in _plain(name))


def outside_world(directory: Path, clock: Callable[[], datetime] | None = None) -> World:
    """A story's outside as a case's `world`: `clock` is the test's own time.

    Without a clock the runner gives each trial's, which exists only once the trial has opened.
    """
    return World({}, {}, {}, {}, outside=Outside(read_outside(directory / "outside.yaml"), clock))
