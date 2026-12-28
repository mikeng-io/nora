"""Which rows name the acquaintance they tell something of, by the rules alone."""

from __future__ import annotations

from dataclasses import replace

import pytest

from nora.domain.lineage import ACQUAINTANCE, ROW, Lineage, LineageEntry
from nora.memory.domain.admission import Admitted, Refusal
from nora.memory.domain.admission_proposals import Link, PassContext, Proposal
from nora.memory.domain.told_of import acquaintances_in
from tests.unit.test_cognitive_graph_admission import (
    CLAIM,
    ENTITY,
    ENTITY_LINK,
    MERGE,
    NEW_CLAIM,
    NEW_INTENTION,
    PASS,
    _one,
)

PAUL = replace(ENTITY, id="paul", lineage=Lineage.of({ROW: [LineageEntry(ACQUAINTANCE, "paul")]}))
ABOUT_PAUL = replace(ENTITY_LINK, source="new", target=PAUL.id)


@pytest.mark.parametrize("context", [PASS, replace(PASS, room=None)])
@pytest.mark.parametrize(("proposal", "told_of"), [
    (replace(NEW_CLAIM, links=(ABOUT_PAUL,)), {"paul"}),
    (replace(NEW_CLAIM, links=(ABOUT_PAUL,), sort="plan"), set()),
    (replace(NEW_CLAIM, links=(ABOUT_PAUL,), sort="ongoing"), {"paul"}),
    (replace(NEW_INTENTION, citations=("item",), links=(ABOUT_PAUL,)), {"paul"}),
    (NEW_CLAIM, set()),
], ids=["note", "plan", "ongoing", "intention", "about nobody"])
def test_a_row_names_the_acquaintance_it_tells_of_unless_it_is_a_plan(
    context: PassContext, proposal: Proposal, told_of: set[str],
) -> None:
    written = _one(proposal, extra=(PAUL,), context=context)
    assert isinstance(written, Admitted), written
    assert acquaintances_in(written.row.lineage) == told_of


def test_what_a_plan_cites_or_draws_on_still_names_the_acquaintance() -> None:
    note = replace(CLAIM, id="note", lineage=PAUL.lineage)
    drawn = Link(type="draws_on", basis="inferred", source="new", target="note",
                 reasoning="deduced", confidence="high")
    written = _one(replace(NEW_CLAIM, sort="plan", links=(ABOUT_PAUL, drawn)), extra=(PAUL, note))
    assert isinstance(written, Admitted) and acquaintances_in(written.row.lineage) == {"paul"}


def test_an_acquaintance_is_never_merged() -> None:
    paul = {"extra": (PAUL,)}
    assert _one(replace(MERGE, source=PAUL.id), **paul) == Refusal("invalid_merge", "source")
    assert _one(replace(MERGE, survivor=PAUL.id), **paul) == Refusal("invalid_merge", "survivor")
