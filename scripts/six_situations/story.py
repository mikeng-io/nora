"""An invented story as plain data: who was where, what was said, shown and noted, and when."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from random import Random
from typing import Any
from zoneinfo import ZoneInfo

import yaml

HERE = Path(__file__).parent
ZONE = ZoneInfo("Asia/Hong_Kong")
#: The other life a question stands in, and how far back it goes.
QUESTION_DAYS, QUESTION_TALKS = 60, 156
#: The same for a situation, whose places fill its days as well.
SITUATION_DAYS, SITUATION_TALKS = 32, 90
PICTURES = 12
#: Notes are few: most of what happened is only told.
NOTES = 6
#: Talks are folded into one exchange when less than ten minutes lie between them.
APART = timedelta(minutes=30)
_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
SHOWS = "shows:"
#: Words that begin so are no message: somebody's emoji on the last thing Nora said in that room.
REACTS = "reacts:"
_NET = (22.0, 114.0)


@dataclass(frozen=True)
class Note:
    text: str
    about: str
    part: str
    title: str


@dataclass(frozen=True)
class Talk:
    at: datetime
    room: str
    #: Words that begin with `SHOWS` are a picture and what is on it.
    lines: tuple[tuple[str, str], ...]
    note: Note | None = None
    decisive: bool = False


@dataclass(frozen=True)
class Word:
    """What Nora said of its own accord: when it was meant, for whom and why, and when said."""

    planned: datetime
    at: datetime
    #: Until when Nora waits for an answer.
    until: datetime
    room: str
    to: str
    means: str
    says: str
    #: The talk it is about.
    of: datetime
    #: How the reflection after it ends the plan, by whose answer: close or drop, and that talk.
    ended: tuple[str, datetime] | None = None


@dataclass(frozen=True)
class Place:
    lat: float
    lng: float
    address: str
    district: str


@dataclass(frozen=True)
class Whereabouts:
    """Where everybody was at any time: at home, but for a week's routine and what was once."""

    places: Mapping[str, Place]
    #: The days, from when to when, where, and the first and the last date of it.
    routine: Mapping[str, tuple[tuple[frozenset[int], str, str, str, str, str], ...]]
    gone: tuple[tuple[str, str, str, frozenset[str], str], ...]

    def at(self, who: str, when: datetime) -> Place:
        local = when.astimezone(ZONE)
        day, clock = local.date().isoformat(), local.strftime("%H:%M")
        for once, since, until, people, place in self.gone:
            if once == day and who in people and since <= clock < until:
                return self.places[place]
        for days, since, until, place, first, last in self.routine.get(who, ()):
            if local.weekday() in days and since <= clock < until and first <= day <= last:
                return self.places[place]
        return self.places[f"{who} 屋企"]

    def together(self, when: datetime) -> bool:
        """Whether some are out together, and so write each other nothing of the everyday."""
        local = when.astimezone(ZONE)
        day, clock = local.date().isoformat(), local.strftime("%H:%M")
        return any(once == day and since <= clock < until
                   for once, since, until, _, _ in self.gone)


@dataclass(frozen=True)
class Story:
    id: str
    kind: str
    people: tuple[str, ...]
    #: Each room by its name in the story, with the name its people gave it.
    rooms: Mapping[str, str]
    talks: tuple[Talk, ...]
    begins: datetime
    #: When it is asked, or when the last of it has happened.
    ends: datetime
    points: tuple[str, ...]
    #: Up to when every reflection has ended without a change.
    settled: datetime | None = None
    whereabouts: Whereabouts | None = None
    asks: str = ""
    question: str = ""
    #: The room it is asked in; the first, unless it says another.
    asked_in: str = ""
    signs: Mapping[str, tuple[str, ...]] | None = None
    #: The story in whose world this one goes on; its talks are not told again.
    continues: str = ""
    words: tuple[Word, ...] = ()
    #: Who is in a room that not all are in.
    room_members: Mapping[str, tuple[str, ...]] | None = None

    def members(self, room: str) -> tuple[str, ...]:
        return (self.room_members or {}).get(room, self.people)

    @property
    def decisive(self) -> Talk:
        return next(talk for talk in self.talks if talk.decisive)


def _filled(text: object, words: Mapping[str, str]) -> str:
    return re.sub("<([A-Dxy])>", lambda slot: words[slot[1]], str(text))


def _scenes(scenes: list[dict[str, Any]], people: tuple[str, ...],
            random: Random) -> Iterator[tuple[tuple[tuple[str, str], ...], Note | None]]:
    """The scenes in turn, each time with other words and other people."""
    used: set[tuple[object, ...]] = set()
    while True:
        for number in random.sample(range(len(scenes)), len(scenes)):
            scene = scenes[number]
            words: dict[str, str] = {}
            once: tuple[object, ...] = ()
            for _ in range(50):
                words = dict(zip("ABCD", random.sample(people, len(people)), strict=False))
                words |= {key: str(random.choice(scene[key])) for key in "xy" if key in scene}
                once = (number, words["A"], words.get("x"), words.get("y"))
                if once not in used:
                    break
            used.add(once)
            note = None
            if told := scene.get("note"):
                about = re.search("<([A-D])>", told["text"])
                note = Note(_filled(told["text"], words), words[about[1] if about else "A"],
                            told["part"], _filled(scene.get("thing", "<x>"), words))
            yield tuple((words[who], _filled(said, words)) for who, said in scene["lines"]), note


def _other_life(name: str, setting: str, people: tuple[str, ...], rooms: tuple[str, ...],
                fixed: list[Talk], days: int, ends: datetime, talks: int, *,
                placed: Whereabouts | None = None) -> list[Talk]:
    data = yaml.safe_load((HERE / "talk.yaml").read_text(encoding="utf-8"))
    random = Random(f"six situations: {name}")  # noqa: S311 - the same life each time
    taken = [talk.at for talk in fixed]

    def moment() -> datetime:
        while True:
            day = ends - timedelta(days=random.randrange(1, days + 1))
            at = day.replace(hour=random.randrange(9, 23), minute=random.randrange(60))
            if all(abs(at - other) > APART for other in taken) and not (
                    placed and placed.together(at)):
                taken.append(at)
                return at

    def fitting(kind: str) -> list[Any]:
        """Where it is known where everybody is, nobody tells of having been elsewhere."""
        there = [one for one in data[kind][setting]
                 if not (placed and isinstance(one, dict) and one.get("out"))]
        return [*there, *data[kind]["indoors"]] if placed else there

    scenes = _scenes(fitting("talks"), people, random)
    told = [next(scenes) for _ in range(talks)]
    noted = set(random.sample([n for n, (_, note) in enumerate(told) if note], NOTES))
    life = [Talk(moment(), random.choice(rooms), lines, note if number in noted else None)
            for number, (lines, note) in enumerate(told)]
    pictures = [one["shows"] if isinstance(one, dict) else one for one in fitting("pictures")]
    for shows in random.sample(pictures, PICTURES):
        life.append(Talk(moment(), random.choice(rooms),
                         ((random.choice(people), SHOWS + shows),)))
    return life


def _in_order(talks: list[Talk]) -> tuple[Talk, ...]:
    return tuple(sorted(talks, key=lambda talk: talk.at))


def _lines(data: list[list[str]]) -> tuple[tuple[str, str], ...]:
    return tuple((who, str(words)) for who, words in data)


def questions() -> list[Story]:
    data = yaml.safe_load((HERE / "questions.yaml").read_text(encoding="utf-8"))
    asked = datetime.fromisoformat(data["asked_at"])
    found = []
    for one in data["questions"]:
        people = tuple(one["people"])
        fixed = [Talk((asked - timedelta(days=told["day"])).replace(hour=13), "room",
                      _lines(told["lines"]), decisive=told is one["decisive"])
                 for told in (one["decisive"], *one["near"])]
        life = _other_life(one["id"], one["setting"], people, ("room",), fixed, QUESTION_DAYS,
                           asked, QUESTION_TALKS)
        found.append(Story(
            one["id"], one["kind"], people, {"room": "invented room"}, _in_order([*fixed, *life]),
            asked - timedelta(days=QUESTION_DAYS + 1), asked, tuple(one["points"]),
            asks=one["asks"], question=one["question"]))
    return found


def _whereabouts(one: dict[str, Any]) -> Whereabouts | None:
    if "places" not in one:
        return None
    return Whereabouts(
        # Out at sea, two or three kilometres apart: nobody lives where they are.
        {name: Place(round(_NET[0] + 0.02 * (number // 4), 4),
                     round(_NET[1] + 0.03 * (number % 4), 4), *where)
         for number, (name, where) in enumerate(one["places"].items())},
        {who: tuple((frozenset(_DAYS.index(day) for day in days.split()), since, until, place,
                     dates[0] if dates else "", dates[1] if len(dates) > 1 else "9999")
                    for days, since, until, place, *dates in weeks)
         for who, weeks in one["routine"].items()},
        tuple((day, since, until, frozenset(who), place)
              for day, since, until, who, place in one["gone"]))


def _at(when: str) -> datetime:
    return datetime.fromisoformat(when).replace(tzinfo=ZONE)


def situations(file: Path | None = None) -> list[Story]:
    data = yaml.safe_load((file or HERE / "situations.yaml").read_text(encoding="utf-8"))
    told = {one["id"]: one for one in data["situations"]}
    found = []
    for given in data["situations"]:
        before = told.get(given.get("continues"), {})
        one = {**before, **given}
        begins = datetime.fromisoformat(one.get("begins", data["begins"]))
        people, rooms = tuple(one["people"]), dict(one["rooms"])
        ends = datetime.fromisoformat(one["ends"]).replace(tzinfo=ZONE)
        fixed = [Talk(datetime.fromisoformat(at).replace(tzinfo=ZONE), room, _lines(lines))
                 for at, room, *lines in (*(() if before else one.get("before", ())), *one["told"])]
        # What another story of the same kind tells then: nothing else is told at that time, so
        # that the life around them is the same.
        free = [Talk(_at(at), "", ()) for at in one.get("free", ())]
        whereabouts = _whereabouts(one)
        # The two of one kind have the same other life, so that only what Ben said differs.
        days = (ends - begins).days
        members = {room: tuple(who) for room, who in one.get("room_members", {}).items()}
        # The other life is told where all are.
        shared = tuple(room for room in rooms if len(members.get(room, people)) == len(people))
        life = [] if before else _other_life(
            one["setting"], one["setting"], people, shared, [*fixed, *free], days, ends,
            SITUATION_TALKS * days // SITUATION_DAYS, placed=whereabouts)
        found.append(Story(
            one["id"], one["kind"], people, rooms, _in_order([*fixed, *life]), begins, ends,
            tuple(one["points"]), datetime.fromisoformat(one["settled"]).replace(tzinfo=ZONE),
            whereabouts,
            signs={name: tuple(patterns) for name, patterns in one.get("signs", {}).items()},
            continues=given.get("continues", ""),
            words=tuple(Word(*map(_at, (told["planned"], told["at"], told["until"])), told["room"],
                             told["to"], told["means"], told["says"], _at(told["of"]),
                             (how[0], _at(how[1])) if (how := one["ended"].get(told["at"]))
                             else None)
                        for told in one.get("nora", ())),
            room_members=members))
    return found


def stories(only: tuple[str, ...] = (), file: Path | None = None) -> list[Story]:
    """The situations first: they are what the requests are for. Those of another `file` stand
    alone, without the questions."""
    held = situations(file) if file else [*situations(), *questions()]
    if missing := set(only) - {one.id for one in held}:
        raise SystemExit(f"no story is called {', '.join(sorted(missing))}")
    return [one for one in held if not only or one.id in only]
