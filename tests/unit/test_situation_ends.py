"""Which old situations are over: a reading says what a note tells of, code decides."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from nora.memory.app.situation_ends import find_ends, render_ends
from nora.memory.domain.situation_ends import OpenSituation, SituationEnd, end_of

ZONE = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 12, 25, 4, tzinfo=UTC)
TOLD = datetime(2026, 11, 2, 3, tzinfo=UTC)
DINNER = "Generated dinner at the harbour on 7 November."
RELEASE = "Release 8.0.3 goes to the client on 23 December."


def _held(text=DINNER, *, told_at=TOLD, id_="one", valid_from=None, audience=("room",)):
    return OpenSituation("u", id_, text, told_at, valid_from, audience)


def _event(last_day, words):
    return {"kind": "event", "last_day": last_day, "words": words}


@pytest.mark.parametrize("held,said,ends", [
    (_held(), _event("2026-11-07", "7 November"), "2026-11-08T00:00:00+08:00"),
    (_held(), {"kind": "exchange"}, "2026-11-02T11:00:00+08:00"),
    (_held(RELEASE), _event("2026-12-22", "23 December"), "no day in its words"),
    (_held(RELEASE), _event("2026-12-23", "23 December"), "still to come"),
    (_held(RELEASE, told_at=NOW - timedelta(days=20)), {"kind": "exchange"}, "too recent"),
    (_held(), _event("2026-11-07", "on 7 November, at noon"), "no day in its words"),
    (_held(), _event("2024-11-07", "7 November"), "no day in its words"),
    (_held(), _event(None, None), "no day in its words"),
    (_held(), _event("7 November", "7 November"), "no day in its words"),
    (_held(valid_from=NOW), _event("2026-11-07", "7 November"), "open"),
    (_held(), {"kind": "open"}, "open"),
    (_held(), {"kind": "over"}, "not answered"),
    (_held(), None, "not answered"),
], ids=["a dinner's day", "an old exchange", "another day than its words say",
        "one whole day ago is not clearly past", "a recent exchange", "words the note lacks",
        "long before it was told", "no day", "no date", "it had not begun", "open",
        "an unknown kind", "nothing"])
def test_an_end_is_given_only_where_the_note_shows_it(held, said, ends):
    end = end_of(held, said, NOW, ZONE)
    assert (end.valid_to.astimezone(ZONE).isoformat() if isinstance(end, SituationEnd)
            else end) == ends


class _Situations:
    def __init__(self, *held):
        self.held = held

    async def without_end(self, before, limit):
        assert before == NOW - timedelta(days=2)
        return self.held[:limit], 3


class _Model:
    def __init__(self, *replies):
        self.replies, self.prompts = list(replies), []

    async def complete(self, *, system, prompt):
        self.prompts.append(prompt)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        return SimpleNamespace(content=json.dumps({"notes": reply}), finish_reason="stop")


async def _found(model, *held):
    async def sleep(_):
        return None

    found, _ = await find_ends(
        _Situations(*held), model, NOW, ZONE, per_minute=12, limit=100, sleep=sleep)
    return found


async def test_situations_of_different_readers_are_read_apart_and_only_counts_are_printed():
    model = _Model([{"n": 1, **_event("2026-11-07", "7 November")}], [{"n": 1, "kind": "open"}])
    found = await _found(model, _held(), _held(RELEASE, id_="two", audience=("direct",)))
    assert [end.id for end in found.ends] == ["one"] and found.kept == {"open": 1}
    assert [DINNER in prompt for prompt in model.prompts] == [True, False]
    assert 'recorded="2026-11-02 Mon"' in model.prompts[0]
    printed = "\n".join(render_ends(found))
    assert "5, 3 left alone" in printed and "harbour" not in printed


async def test_a_model_that_is_away_ends_nothing_and_is_asked_three_times():
    model = _Model(ConnectionError("generated"))
    found = await _found(model, *(_held(id_=str(n), audience=(n,)) for n in range(5)))
    assert (found.ends, found.kept, len(model.prompts), found.stopped) == (
        [], {"not answered": 5}, 3, True)
