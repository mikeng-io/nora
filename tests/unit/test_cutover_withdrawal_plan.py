"""What a withdrawal does to claims and intentions, decided without a database."""

from __future__ import annotations

import pytest

from nora.memory.domain.cutover_rules import GraphImportError
from nora.memory.domain.cutover_withdrawal import (
    GraphNode,
    ListedItem,
    Rulings,
    plan_withdrawals,
)

UNIT = "generated-unit"
STANDING = {"gone": "withdrawn", "seen": "readable", "old": "expired", "rebuilt": "replaced"}


def claim(name, *cites, rests=(), state="live", replaces=None):
    return GraphNode(name, state, replaces, frozenset(cites), frozenset(rests))


def plan(claims, *, intentions=(), withdrawn=(), rulings=None):
    return plan_withdrawals(
        UNIT, claims=claims, intentions=intentions, standing=STANDING, withdrawn=withdrawn,
        rulings=rulings or Rulings(),
    )


@pytest.mark.parametrize(("cites", "hidden", "recounted"), [
    (("gone",), True, False),
    (("gone", "old"), True, False),
    (("gone", "rebuilt"), True, False),
    (("gone", "seen"), False, True),
    (("old",), False, False),
    (("rebuilt",), False, True),
    (("seen",), False, False),
    (("a-topic",), False, False),
    (("gone", "a-topic"), True, False),
    ((), False, False),
])
def test_a_claim_goes_when_withdrawn_evidence_left_nothing_readable(cites, hidden, recounted):
    result = plan([claim("c", *cites)])
    assert result.hide_claims == (("c",) if hidden else ())
    assert result.recount_claims == (("c",) if recounted else ())
    assert result.listed == ()


def test_a_claim_goes_with_the_last_claim_it_rests_on():
    result = plan([
        claim("far", rests=["near"]), claim("near", rests=["source"]), claim("source", "gone"),
        claim("held", rests=["source", "other"]), claim("other", "seen"),
        claim("cites-too", "seen", rests=["source"]),
        claim("expired-too", "old", rests=["source"]),
    ])
    assert set(result.hide_claims) == {"far", "near", "source"}


def test_a_claim_already_withdrawn_takes_its_dependents_but_is_not_hidden_again():
    result = plan([claim("source", "seen", state="hidden"), claim("near", rests=["source"])])
    assert result.hide_claims == ("near",)


def test_a_claim_leaves_with_every_revision_and_only_the_current_one_is_hidden():
    result = plan([
        claim("first", "seen", state="superseded"),
        claim("second", "gone", replaces="first"),
        claim("rests-on-first", rests=["first"]),
    ])
    assert set(result.hide_claims) == {"second", "rests-on-first"}
    assert result.listed == ()


@pytest.mark.parametrize(("verdict", "hidden"), [
    (None, ("second",)), ("withdrawn", ("second",)), ("keep", ()),
])
def test_an_older_revision_that_lost_its_ground_is_a_question(verdict, hidden):
    item = ListedItem("revision", UNIT, "first")
    result = plan(
        [claim("first", "gone", state="superseded"), claim("second", "seen", replaces="first")],
        rulings=Rulings({item: verdict} if verdict else {}),
    )
    assert result.listed == (item,)
    assert result.hide_claims == hidden


def test_older_revisions_are_hidden_when_no_current_one_is_left():
    result = plan([
        claim("first", "gone", state="superseded"),
        claim("second", state="tombstoned", replaces="first"),
    ])
    assert result.hide_claims == ("first",)
    assert result.listed == ()


@pytest.mark.parametrize(("verdict", "gone"), [
    (None, ("i",)), ("withdrawn", ("i",)), ("keep", ()),
])
def test_an_intention_that_lost_its_ground_is_a_question(verdict, gone):
    item = ListedItem("intention", UNIT, "i")
    result = plan(
        [claim("source", "gone")],
        intentions=[claim("i", rests=["source"], state="open"),
                    claim("fine", "seen", state="open"),
                    claim("was", "gone", state="tombstoned")],
        rulings=Rulings({item: verdict} if verdict else {}),
    )
    assert result.listed == (item,)
    assert result.tombstone_intentions == gone


def test_a_ruling_withdraws_what_its_evidence_would_keep():
    result = plan(
        [claim("c", "seen"), claim("near", rests=["c"])],
        intentions=[claim("i", "seen", state="open")], withdrawn=["c", "i"],
    )
    assert set(result.hide_claims) == {"c", "near"}
    assert result.tombstone_intentions == ("i",)


@pytest.mark.parametrize("rulings", [
    {"verdicts": {ListedItem("lost_row", UNIT, "m"): "keep"}},
    {"verdicts": {ListedItem("revision", UNIT, "c"): "expired"}},
    {"verdicts": {ListedItem("dispute", UNIT, "d"): "withdrawn"}},
    {"disputes": {ListedItem("person", UNIT, "p"): ()}},
])
def test_a_ruling_that_does_not_fit_its_case_is_refused(rulings):
    with pytest.raises(GraphImportError) as refused:
        Rulings(**rulings)
    assert refused.value.code == "invalid_ruling"
