"""The rules of a group's music, against the cases the portal's own rules are run by too."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from nora.music.domain.rules import Found, GroupMusic, Song

START = datetime(2026, 12, 22, 20, 0, tzinfo=UTC)
SHARED = Path(__file__).parents[2] / "fixtures" / "group_music.json"
CASES = json.loads(SHARED.read_text())["cases"]


def _song(song_id: str, added_by: str | None = "mei") -> Song:
    return Song(song_id, Found(song_id, song_id, None, 200), added_by)


def _step(
    s: GroupMusic, what: str, subject: Any, more: dict[str, Any], now: datetime,
) -> GroupMusic:
    match what:
        case "add":
            return s.add(_song(subject), now)
        case "pick":
            return s.pick(_song(subject, None))
        case "past":
            return s.go_past(subject, now)
        case "pause":
            return s.pause(now, subject)
        case "resume":
            return s.resume(now, subject)
        case "sooner":
            return s.put_next(subject)
        case "remove":
            return s.remove(subject)
        case "play_here":
            return s.play_on(subject, "mei", now)
        case "stop_here":
            return s.stop_on(subject, now)
        case "heard":
            return s.report(subject, more["song"], more["at"], now)
    raise AssertionError(what)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["name"])
def test_a_groups_music_follows_the_shared_cases(case: dict[str, Any]) -> None:
    s = GroupMusic()
    for at, what, subject, *more in case["steps"]:
        s = _step(s, what, subject, more[0] if more else {}, START + timedelta(seconds=at))
    now = START + timedelta(seconds=case["at"])
    seen = {
        "order": [s.now.song.id if s.now else None, *(x.id for x in s.next)],
        "before": [x.id for x in s.before],
        "position": s.reached(now),
        "paused": s.now is not None and s.now.paused,
        "player": s.player.device if s.player else None,
        "quiet": s.quiet(now),
    }
    assert {k: seen[k] for k in case["expect"]} == case["expect"]


def test_a_change_moves_the_turn_and_a_step_that_changes_nothing_does_not() -> None:
    one = GroupMusic().add(_song("a"), START)
    assert (one.turn, one.add(_song("a"), START), one.go_past("b", START)) == (1, one, one)


def test_a_device_cannot_say_it_is_past_the_end_of_the_song() -> None:
    s = GroupMusic().add(_song("a"), START).play_on("one", "mei", START)
    assert s.report("one", "a", 9_999.0, START).reached(START) == 200.0
