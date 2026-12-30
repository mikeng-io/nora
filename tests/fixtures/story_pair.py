"""A tiny invented story of two people: five lines in their room, one to Nora alone, one walk."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

#: Every word of ours in what is written for the judge, and in the notes on people, holds it.
MARK = "OUR-MARK"


def _place(name: str, district: str, *, east_km: float) -> dict[str, Any]:
    """A place on the open sea of the equator, so far east of its corner."""
    return {"name": name, "district": district, "lat": 0.0, "lng": east_km / 111.32}


_FLAT = _place("Kai's flat", "West Side", east_km=100.0)
_PIER = _place("Pier Cafe", "East Side", east_km=102.0)
_FIELDS = ("id", "at", "type", "who", "room", "text", "quotes", "mentions", "link", "picture",
           "place", "until", "voice")

STORY = f"""\
name: pair
timezone: Asia/Hong_Kong
starts: "2026-11-20T08:00:00+08:00"
ends: "2026-11-20T20:00:00+08:00"
people:
  kai:
    name: Kai
    accounts: {{signal: "+85200000001", instagram: "9000000001"}}
    member: true
    shares_location: true
    about: {MARK}-about-kai
  lou:
    name: Lou
    accounts: {{signal: "+85200000002"}}
    member: true
    shares_location: false
    about: {MARK}-about-lou
rooms:
  table: {{platform: signal, kind: group, title: Kai and Lou, people: [kai, lou]}}
  dm_lou: {{platform: signal, kind: direct, title: Lou and Nora, people: [lou]}}
decisions:
  rain:
    case: {MARK}-case
    live_until: "2026-11-20T11:50:00+08:00"
    watch_until: "2026-11-20T12:30:00+08:00"
"""
OUTSIDE = """\
- service: web_page
  asks: {url: "https://sky.example/today"}
  state: ok
  answer: {title: Sky today, summary: Rain from three.}
"""


def _event(identifier: str, at: str, kind: str, who: str, **said: Any) -> dict[str, Any]:
    until = said.pop("until", None)
    return dict.fromkeys(_FIELDS) | {
        "id": identifier, "at": f"2026-11-20T{at}+08:00", "type": kind, "who": who,
        "until": until and f"2026-11-20T{until}+08:00"} | said


EVENTS = (
    _event("p1", "08:00:00", "stay", "kai", place=_FLAT, until="11:00:00"),
    _event("m1", "10:00:00", "message", "kai", room="table", text="lunch at the pier?"),
    _event("m2", "10:00:20", "message", "lou", room="table", text="yes, one o'clock", quotes="m1"),
    _event("d1", "10:05:00", "message", "lou", room="dm_lou",
           text="I am bringing a cake, keep it to yourself"),
    _event("p2", "11:00:00", "way", "kai", place={"from": _FLAT, "to": _PIER}, until="11:25:00"),
    _event("p3", "11:25:00", "stay", "kai", place=_PIER, until="15:00:00"),
    _event("m3", "11:40:00", "picture", "kai", room="table", text="got a table", picture={
        "description": "A small round table by a window with a view of ferries.", "file": None}),
    _event("m4", "11:41:00", "message", "lou", room="table",
           voice="ten minutes late, order me a coffee"),
    _event("m5", "11:50:00", "message", "kai", room="table", text="@Nora is it going to rain?",
           mentions=["nora"], link={"url": "https://sky.example/today", "title": "Sky today"}),
)


def write_pair(directory: Path) -> Path:
    """The story as its author leaves it, with what is written for the judge beside it."""
    directory.mkdir()
    for name, text in {
        "story.yaml": STORY, "outside.yaml": OUTSIDE, "marks.yaml": f"rain: {MARK}-events\n",
        "right.md": f"{MARK}-right: she says that it will rain.\n",
        "events.jsonl": "".join(json.dumps(event) + "\n" for event in EVENTS),
    }.items():
        (directory / name).write_text(text, encoding="utf-8")
    return directory
