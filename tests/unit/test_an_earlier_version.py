"""Which earlier versions gave way to the next one, and may be told as what a row said before."""

from dataclasses import replace

import pytest

from nora.memory.domain.holdings import gave_way
from nora.memory.domain.query_engine import GraphRow

SITUATION = GraphRow("unit", "claim:was", "claim", "claim", "superseded", None, part="situation")


def test_a_replaced_situation_or_plan_gave_way():
    assert gave_way(SITUATION)
    assert gave_way(replace(SITUATION, kind="intention", part=None))


@pytest.mark.parametrize("change", [
    {"deleted_source": True}, {"revoked": True}, {"unavailable": "withheld"},
    {"state": "hidden"}, {"state": "live"}, {"part": "trait"}, {"part": "guess"}])
def test_one_that_is_withheld_stands_or_is_about_somebody_did_not(change):
    assert not gave_way(replace(SITUATION, **change))
