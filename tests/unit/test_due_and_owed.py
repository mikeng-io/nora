"""By which day a situation has to be done and who owes it to whom: as its writer says it, kept
through revisions, on the list, and as Nora reads it."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from nora.domain.prompt import HKT
from nora.memory.adapters.graph_row_render import render_graph_row
from nora.memory.domain.admission import Refusal
from nora.memory.domain.admission_proposals import CreateClaim, Revise, RowFacts, Scope
from nora.memory.domain.graph_operations import WAKE_OPERATIONS, parse_graph_operation
from nora.memory.domain.matters import SILENT_FOR, is_matter, on_list, overdue
from nora.memory.domain.revisions import with_owed
from tests.builders import HONG_KONG
from tests.unit.test_graph_row_render import CLAIM, NOW, RENDER
from tests.unit.test_revisions import CONTEXT, _revised

DUE = date(2026, 10, 2)
OWED = {"due": DUE, "owed_by": "ben", "owed_to": "ada"}


def _said(part: str, **fields: object):
    return parse_graph_operation({
        "op": "create_claim", "part": part, "content": "It stands.", "citations": ["message-1"],
        "reasoning": "deduced", "confidence": "high", **fields}, CONTEXT, WAKE_OPERATIONS, {},
        zone=HONG_KONG)


@pytest.mark.parametrize(("said", "held"), [
    ("2026-10-02", DUE), ("2026-10-02T23:30+08:00", DUE),
    ("2026-10-02T17:00+00:00", date(2026, 10, 3)), ("", None), (None, None),
], ids=["a day", "with its hour", "an hour that is the next day here", "empty", "nothing"])
def test_what_has_to_be_done_by_a_day_says_that_day_alone(said, held):
    assert _said("situation", due=said).due == held
    assert _said("fact", due=said).due is None


@pytest.mark.parametrize("said", ["next Friday", "2026-10-9", 20261002, "9999-12-31",
                                  "0001-01-01T00:00+14:00"])
def test_a_day_that_cannot_be_read_goes_back_and_takes_no_held_one_away(said):
    for operation in ({"op": "create_claim"}, {"op": "revise", "base": "claim-1"}):
        assert _said("situation", due=said, **operation) == Refusal("invalid_field", "due")


@pytest.mark.parametrize(("said", "kept"), [
    ({}, OWED),
    ({"valid_from": "2026-10-09T00:00+08:00"}, OWED),
    ({"due": "2026-10-05"}, OWED | {"due": date(2026, 10, 5)}),
    ({"due": ""}, OWED | {"due": None}),
    ({"owed_by": "cleo"}, OWED | {"owed_by": "cleo"}),
    ({"owed_by": "", "owed_to": ""}, {"due": DUE}),
    ({"owed_to": None}, OWED),
], ids=["not named", "another day it takes place on", "due later", "due no more",
        "somebody else does it", "nobody owes it", "null"])
def test_a_revision_keeps_when_it_is_due_and_who_owes_it_until_it_says_otherwise(said, kept):
    now, _ = _revised("situation", OWED, **said)
    assert {name: now.get(name) for name in OWED} == dict.fromkeys(OWED) | kept


def test_whom_a_claim_held_already_it_keeps_when_they_are_known_here_no_more():
    said = CreateClaim(id="new", basis="inferred", scope=Scope("unit"), content="It stands.",
                       part="situation", owed_by="ben", owed_to="gone")
    was = {"old": RowFacts("old", "claim", "inferred", "live", "unit", part="situation",
                           parts={"owed_by": "ada", "owed_to": "gone"})}
    known = {"ben": "person-ben"}
    again, nobody = with_owed(Revise(base="old", replacement=said), known, was)
    assert (again.replacement.owed_by, again.replacement.owed_to, nobody) == (
        "person-ben", "gone", ())
    new, nobody = with_owed(said, known, was)
    assert (new.owed_by, new.owed_to, nobody) == ("person-ben", None, ("owed_to",))


def test_a_day_that_has_passed_ends_nothing_and_leaves_the_list_a_month_later():
    last_moment = datetime(2026, 10, 2, 23, 59, tzinfo=HKT)
    over = last_moment + timedelta(minutes=1)
    assert not overdue(DUE, last_moment, HONG_KONG) and overdue(DUE, over, HONG_KONG)
    assert not overdue(None, over, HONG_KONG)
    assert not overdue(DUE, over, ZoneInfo("Europe/Lisbon")), "the day is not over there"
    told = over - timedelta(days=90)
    for now, shown in ((over, True), (over + SILENT_FOR - timedelta(minutes=1), True),
                       (over + SILENT_FOR, False)):
        assert on_list(None, None, told, now, due=DUE, zone=HONG_KONG) is shown
    assert not on_list(None, told, told, last_moment, due=DUE, zone=HONG_KONG), "one that has ended"
    assert is_matter(None, None, None, last_moment, held=False, due=DUE, zone=HONG_KONG)
    assert not is_matter(None, None, None, over, held=False, due=DUE, zone=HONG_KONG)


@pytest.mark.parametrize(("changes", "said"), [
    ({}, "To be done by Fri 2026-10-02, overdue. Owed by ben to ada."),
    ({"due": NOW.date()}, "To be done by Mon 2026-11-02. Owed by ben to ada."),
    ({"valid_to": NOW - timedelta(days=1)}, "To be done by Fri 2026-10-02. Owed by ben to ada."),
    ({"valid_to": NOW + timedelta(days=1)},
     "To be done by Fri 2026-10-02, overdue. Owed by ben to ada."),
    ({"owed": ("nora", None), "due": None}, "Owed by nora."),
], ids=["passed", "today", "done", "passed though it goes on", "nobody said for whom"])
def test_nora_reads_when_it_is_due_and_who_owes_it(changes, said):
    row = replace(CLAIM, part="situation", **{"due": DUE, "owed": ("ben", "ada")} | changes)
    assert f" {said} Cites" in render_graph_row(row, **RENDER)
    assert datetime(2026, 11, 2, 12, tzinfo=UTC) == NOW
