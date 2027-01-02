"""What comes back at fixed times: as its writer says it, when it comes next, and as Nora reads
it."""

from dataclasses import replace
from datetime import datetime

import pytest

from nora.domain.prompt import HKT
from nora.memory.adapters.graph_row_render import render_graph_row
from nora.memory.domain.admission import Refusal
from nora.memory.domain.comes_back import next_time, told
from tests.builders import HONG_KONG
from tests.unit.test_due_and_owed import _said
from tests.unit.test_graph_row_render import CLAIM, RENDER
from tests.unit.test_revisions import _revised

#: A Saturday afternoon.
NOW = datetime(2026, 12, 26, 16, tzinfo=HKT)
TUESDAYS = {"every": "weekly", "at": "2026-12-01T19:00+08:00"}


@pytest.mark.parametrize(("said", "words"), [
    (TUESDAYS, "Comes back every week, next on Tue 2026-12-29 at 19:00"),
    (TUESDAYS | {"interval": 2}, "Comes back every 2 weeks, next on Tue 2026-12-29 at 19:00"),
    ({"every": "weekly", "at": "2026-12-05"},
     "Comes back every week, next on Sat 2026-12-26, no hour said"),
    ({"every": "weekly", "at": "2026-12-05T15:00+08:00"},
     "Comes back every week, next on Sat 2027-01-02 at 15:00"),
    ({"every": "monthly", "at": "2026-10-31"},
     "Comes back every month, next on Thu 2026-12-31, no hour said"),
    ({"every": "yearly", "at": "2027-03-01"},
     "Comes back every year, next on Mon 2027-03-01, no hour said"),
    ({"every": "daily", "at": "2026-12-01", "until": "2026-12-26"},
     "Comes back every day, next on Sat 2026-12-26, no hour said"),
    (TUESDAYS | {"until": "2026-12-29"},
     "Comes back every week, next on Tue 2026-12-29 at 19:00"),
    (TUESDAYS | {"until": "2026-12-22"}, "Comes back every week, and is over"),
], ids=["a week", "every second week", "today while no hour is known",
        "today once its hour is gone", "the last of a month", "not begun yet", "its last day",
        "its last day at its hour", "after its last day"])
def test_what_comes_back_says_how_often_and_when_next(said, words):
    claim = _said("fact", repeats=said)
    assert told(claim.repeats, NOW, zone=HONG_KONG) == words
    row = replace(CLAIM, part="fact", repeats=claim.repeats)
    assert f" {words}. " in render_graph_row(row, **RENDER | {"now": NOW})
    assert "Comes back" not in render_graph_row(
        replace(row, state="superseded"), **RENDER | {"now": NOW})


def test_a_fact_that_has_ended_comes_back_no_more():
    held = _said("fact", repeats=TUESDAYS).repeats
    row = replace(CLAIM, part="fact", repeats=held)
    for ends, over in ((datetime(2026, 11, 30, tzinfo=HKT), True),
                       (datetime(2026, 12, 28, tzinfo=HKT), True),
                       (datetime(2027, 1, 31, tzinfo=HKT), False)):
        said = render_graph_row(replace(row, valid_to=ends), **RENDER | {"now": NOW})
        assert ("Comes back every week, and is over." in said, "next on" in said) == (
            over, not over)


@pytest.mark.parametrize("said", [
    "every Tuesday", {"every": "weekly"}, TUESDAYS | {"every": "hourly"},
    TUESDAYS | {"at": "Tuesday"}, TUESDAYS | {"until": "summer"}, TUESDAYS | {"interval": 0},
    TUESDAYS | {"days": ["Tue"]}, TUESDAYS | {"every": ["weekly"]},
    {"every": "daily", "at": "9999-12-31T20:00+00:00"},
], ids=["words", "no time", "another step", "a time in words", "an end in words", "no interval",
        "an unknown field", "a list", "the last day there is"])
def test_times_that_cannot_be_counted_go_back_to_their_writer(said):
    assert _said("fact", repeats=said) == Refusal("invalid_field", "repeats")


def test_a_revision_keeps_the_times_until_it_says_otherwise():
    held = _said("fact", repeats=TUESDAYS).repeats
    fact = {"attribute": "other", "value": "Training", "repeats": held}
    assert _revised("fact", fact)[0]["repeats"] == held
    moved = _revised("fact", fact, repeats=TUESDAYS | {"at": "2026-12-03T19:00+08:00"})[0]
    assert next_time(moved["repeats"], NOW,
                     zone=HONG_KONG) == datetime(2026, 12, 31, 19, tzinfo=HKT)
    assert "repeats" not in _revised("fact", fact, repeats={})[0]
    assert _said("situation", repeats=TUESDAYS).repeats is None, "only a fact comes back"
