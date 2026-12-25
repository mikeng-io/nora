"""What a revised claim keeps of the version before, from what its writer sent."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from nora.memory.domain.admission_proposals import PassContext, Revise, RowFacts
from nora.memory.domain.graph_operations import WAKE_OPERATIONS, parse_graph_operation
from nora.memory.domain.revisions import KEPT, NAMES, left_unsaid, with_what_it_keeps

CONTEXT = PassContext("unit", None, False, "wake", "wake", "pass", "", "", "", "", "", "", "", "")
#: The second of October in Hong Kong, and the last minute of it.
DAY, LAST = datetime(2026, 10, 1, 16, tzinfo=UTC), datetime(2026, 10, 2, 15, 59, tzinfo=UTC)
PLAN = {"sort": "plan", "valid_from": DAY, "valid_to": LAST, "part_of_day": "evening"}
FACT = {"attribute": "status", "value": "Waiting", "title": "Release", "summary": "It waits."}
WAITS = ("status", "Waiting")
NAMED = {"title": "Release 8", "summary": "What holds."}


def _revised(part: str, held: dict, **said: object) -> tuple[dict[str, object], object]:
    revision = parse_graph_operation({
        "op": "revise", "base": "claim-1", "part": part, "content": "What holds now.",
        "citations": ["message-1"], "reasoning": "deduced", "confidence": "high", **said,
    }, CONTEXT, WAKE_OPERATIONS, {})
    assert isinstance(revision, Revise), revision
    base = RowFacts("claim-1", "claim", "inferred", "live", "unit", part=part,
                    parts=dict.fromkeys((*NAMES, *KEPT)) | held)
    read = with_what_it_keeps(revision, {"claim-1": base})
    parts = {name: getattr(read.replacement, name) for name in (*NAMES, *KEPT)}
    return ({name: value for name, value in parts.items() if value is not None},
            left_unsaid(read))


@pytest.mark.parametrize(("said", "changed"), [
    ({}, {}),
    ({"sort": "ongoing"}, {"sort": "ongoing"}),
    ({"part_of_day": "morning"}, {"part_of_day": "morning"}),
    ({"valid_from": "2026-10-02T00:00+08:00"}, {}),
    ({"valid_from": "2026-10-02T19:30+08:00"},
     {"valid_from": datetime(2026, 10, 2, 11, 30, tzinfo=UTC), "part_of_day": None}),
    ({"valid_from": "2026-10-03T00:00+08:00"},
     {"valid_from": datetime(2026, 10, 2, 16, tzinfo=UTC), "valid_to": None, "part_of_day": None}),
    ({"valid_from": ""}, {"valid_from": None, "valid_to": None, "part_of_day": None}),
    ({"valid_to": ""}, {"valid_to": None}),
    ({"valid_from": None, "valid_to": None, "sort": None}, {}),
    ({"valid_to": "2026-10-01T12:00+08:00"},
     {"valid_to": datetime(2026, 10, 1, 4, tzinfo=UTC)}),
    ({"valid_from": "2026-10-02T00:00+08:00", "valid_to": "2026-10-01T12:00+08:00"},
     {"valid_to": datetime(2026, 10, 1, 4, tzinfo=UTC)}),
    ({"valid_from": "2026-10-09T00:00+08:00", "valid_to": "2026-10-03T12:00+08:00"},
     {"valid_from": datetime(2026, 10, 8, 16, tzinfo=UTC),
      "valid_to": datetime(2026, 10, 3, 4, tzinfo=UTC), "part_of_day": None}),
], ids=["names nothing", "its sort", "part of the day", "the same day", "an hour of that day",
        "another day", "no day any more", "no last day", "null", "called off before its day",
        "called off with both days named", "called off with another day named"])
def test_a_situation_stands_as_named_and_keeps_the_rest_but_no_part_of_another_day(said, changed):
    kept = {name: value for name, value in (PLAN | changed).items() if value is not None}
    assert _revised("situation", PLAN, **said) == (kept, ((), None))


def test_a_kept_end_never_comes_before_a_new_beginning_and_an_end_alone_stays():
    ends = datetime(2026, 10, 2, 12, tzinfo=UTC)
    late = {"valid_from": "2026-10-02T20:30+08:00"}
    assert "valid_to" not in _revised("situation", {"valid_from": DAY, "valid_to": ends}, **late)[0]
    called_off = {"valid_from": DAY, "valid_to": DAY - timedelta(days=6)}
    for again in ("2026-10-02T00:00+08:00", "2026-10-02T19:30+08:00"):
        kept = _revised("situation", called_off, valid_from=again)[0]
        assert kept["valid_to"] == called_off["valid_to"], "the same day named again reopens it"
    early = {"valid_from": "2026-10-02T10:00+08:00"}
    assert _revised("situation", {"valid_to": ends}, **early)[0]["valid_to"] == ends


@pytest.mark.parametrize(("said", "kept", "told"), [
    ({}, {"attribute": "status", "value": "Waiting"}, (("title", "summary"), WAITS)),
    (NAMED, FACT | NAMED, ((), WAITS)),
    (NAMED | {"title": "Long" * 20}, FACT | NAMED | {"title": None}, (("title",), WAITS)),
    (NAMED | {"value": "Built"}, FACT | NAMED | {"value": "Built"}, ((), None)),
    (NAMED | {"attribute": "role"}, FACT | NAMED | {"attribute": "role"},
     ((), ("role", "Waiting"))),
    (NAMED | {"attribute": "date", "value": "Friday"},
     NAMED | {"attribute": "date", "value": "Friday"}, ((), None)),
    (NAMED | {"value": ""}, NAMED, ((), None)),
], ids=["names nothing", "no value", "a title too long", "a new value", "another attribute",
        "both", "the value taken away"])
def test_a_fact_keeps_its_value_aloud_and_never_an_old_name(said, kept, told):
    assert _revised("fact", FACT, **said) == (
        {name: value for name, value in kept.items() if value is not None}, told)


def test_a_guess_keeps_what_it_expects_and_until_when():
    held = {"prediction": "Built by Friday.", "window_end": LAST}
    assert _revised("guess", held) == (held, ((), None))
