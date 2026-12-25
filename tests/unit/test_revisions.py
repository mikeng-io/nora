"""What a revised claim keeps of the version before, from what its writer sent."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from nora.memory.domain.admission_proposals import PassContext, Revise, RowFacts
from nora.memory.domain.graph_operations import WAKE_OPERATIONS, parse_graph_operation
from nora.memory.domain.revisions import KEPT, SAID_AGAIN, unsaid, with_what_it_keeps

CONTEXT = PassContext("unit", None, False, "wake", "wake", "pass", "", "", "", "", "", "", "", "")
#: The second of October in Hong Kong, and the last minute of it.
DAY, LAST = datetime(2026, 10, 1, 16, tzinfo=UTC), datetime(2026, 10, 2, 15, 59, tzinfo=UTC)
PLAN = {"sort": "plan", "valid_from": DAY, "valid_to": LAST, "part_of_day": "evening"}
FACT = {"attribute": "status", "value": "Waiting", "title": "Release", "summary": "It waits."}
SAID = {"title": "Release 8", "summary": "What holds."}


def _revised(part: str, held: dict, **said: object) -> tuple[dict[str, object], tuple[str, ...]]:
    revision = parse_graph_operation({
        "op": "revise", "base": "claim-1", "part": part, "content": "What holds now.",
        "citations": ["message-1"], "reasoning": "deduced", "confidence": "high", **said,
    }, CONTEXT, WAKE_OPERATIONS, {})
    assert isinstance(revision, Revise), revision
    base = RowFacts("claim-1", "claim", "inferred", "live", "unit", part=part,
                    parts=dict.fromkeys((*SAID_AGAIN, *KEPT)) | held)
    read = with_what_it_keeps(revision, {"claim-1": base})
    parts = {name: getattr(read.replacement, name) for name in (*SAID_AGAIN, *KEPT)}
    return {name: value for name, value in parts.items() if value is not None}, unsaid(read)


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
    ({"valid_to": None}, {"valid_to": None}),
], ids=["names nothing", "its sort", "part of the day", "the same day", "an hour of that day",
        "another day", "no day any more", "no last day"])
def test_a_situation_keeps_what_is_not_named_and_no_part_of_another_day(said, changed):
    kept = {name: value for name, value in (PLAN | changed).items() if value is not None}
    assert _revised("situation", PLAN, **said) == (kept, ())


@pytest.mark.parametrize(("said", "kept", "asked"), [
    ({}, {}, ("title", "summary", "value")),
    (SAID, SAID, ("value",)),
    (SAID | {"attribute": "status"}, SAID, ("value",)),
    (SAID | {"value": "Built"}, SAID | {"attribute": "status", "value": "Built"}, ()),
    (SAID | {"attribute": "date", "value": "Friday"},
     SAID | {"attribute": "date", "value": "Friday"}, ()),
    (SAID | {"value": ""}, SAID, ()),
], ids=["names nothing", "no value", "the attribute alone", "a new value", "another attribute",
        "the value taken away"])
def test_a_fact_never_keeps_an_old_name_or_value_and_is_asked_for_them(said, kept, asked):
    assert _revised("fact", FACT, **said) == (kept, asked)


def test_a_guess_keeps_what_it_expects_and_until_when():
    held = {"prediction": "Built by Friday.", "window_end": LAST}
    assert _revised("guess", held) == (held, ())
