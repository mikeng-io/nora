"""Who may write what to the graph, before anything is asked of the database."""

from __future__ import annotations

from dataclasses import replace
from typing import get_args

import pytest

from nora.memory.domain.admission import Admitted, Refusal
from nora.memory.domain.admission_proposals import (
    AddEdge,
    AnswerDeed,
    CloseIntention,
    CreateClaim,
    Link,
    MergeEntities,
    Occasion,
    PassContext,
    Retire,
    Revise,
    RowFacts,
    Scope,
)
from nora.memory.domain.write_engine import WriteContext, action_of, refused

PASS = PassContext(
    "u", None, False, "wake", "writer", "pass-1", "", "", "", "", "", "", "", "",
)
SAID = {"basis": "inferred", "scope": Scope("u")}
CLAIM = CreateClaim(id="new", content="generated", **SAID)
HELD = RowFacts("held", "claim", "inferred", "live", "u")


def _decided(proposal, *links: tuple[str, str], base: RowFacts | None = None, **more) -> Admitted:
    return Admitted(
        proposal, RowFacts("new", "claim", "inferred", "live", "u"),
        tuple(Link(type="draws_on", source=a, target=b, basis="inferred") for a, b in links),
        base, **more)


WRITES = {
    "add": _decided(CLAIM),
    "join": _decided(AddEdge(id="new", type="draws_on", source="held", target="other", **SAID),
                     ("held", "other")),
    "revise": _decided(Revise(base="held", replacement=CLAIM), base=HELD),
    "end": _decided(Retire(id="new", base="held", **SAID), base=HELD),
}


@pytest.mark.parametrize(("write", "action"), [
    *((write, name) for name, write in WRITES.items()),
    (_decided(MergeEntities(id="new", source="held", survivor="other", **SAID)), "join"),
    (CloseIntention(id="held", witness="other", **SAID), "end"),
    (AnswerDeed(id="new", deed_id="held", revision=1, **SAID), "add"),
])
def test_each_write_is_one_of_the_actions(write, action) -> None:
    assert action_of(write) == action


@pytest.mark.parametrize(("occasion", "may"), [
    ("wake", {"add", "join", "revise", "end"}), ("called", {"add", "join", "revise", "end"}),
    ("proactive", {"add", "join", "revise", "end"}), ("live", {"add", "join", "revise", "end"}),
    ("review", {"add"}), ("recognition", {"add", "end"}), ("operator", {"join", "revise", "end"}),
])
def test_each_writer_makes_only_the_writes_its_authority_allows(occasion, may) -> None:
    context = WriteContext.of_pass(replace(PASS, occasion=occasion), ("held", "other"))
    allowed = {name for name, write in WRITES.items() if refused(context, write) is None}
    assert allowed == may
    assert {refused(context, WRITES[name]) for name in WRITES.keys() - may} <= {
        Refusal("occasion_basis", "basis")}


def test_every_occasion_has_an_authority() -> None:
    for occasion in get_args(Occasion):
        assert WriteContext.of_pass(replace(PASS, occasion=occasion), ()).authority


@pytest.mark.parametrize("write", [
    WRITES["join"], WRITES["revise"], WRITES["end"],
    CloseIntention(id="held", witness="other", **SAID),
    AnswerDeed(id="new", deed_id="held", revision=1, written=("other",), **SAID),
])
def test_a_write_that_names_a_row_its_writer_was_not_shown_is_refused(write) -> None:
    assert refused(WriteContext.of_pass(PASS, ("held", "other")), write) is None
    assert refused(WriteContext.of_pass(PASS, ("other",)), write) == Refusal(
        "citation_not_shown", "citations")


def test_what_a_write_makes_itself_needs_not_have_been_shown() -> None:
    topic = replace(_decided(CLAIM), row=RowFacts("topic", "entity", "inferred", "admitted", "u"))
    about = _decided(CLAIM, ("new", "topic"))
    context = WriteContext.of_pass(PASS, ())
    assert refused(context, replace(about, topics=(topic,))) is None
    assert refused(context, about) == Refusal("citation_not_shown", "citations")
