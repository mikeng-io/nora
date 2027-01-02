"""A reflection's open intentions carry their own read status, not the memory walk's."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from nora.domain.lineage import RoomFacts
from nora.memory.adapters.pass_anchors import AnchorRead
from nora.memory.adapters.pass_assembly import _presentation_order
from nora.memory.domain.pass_declarations import declaration
from nora.memory.domain.query_engine import LINKS_UNREAD, REVISIONS_UNREAD
from nora.memory.domain.retrieval import (
    DEEDS_UNREAD,
    OCCURRENCES_UNREAD,
    SETTLED_UNREAD,
    RetrievalAnchors,
    RetrievalBounds,
    RetrievalResult,
)
from tests.builders import HONG_KONG

NOW = datetime(2026, 10, 2, 10, 48, tzinfo=UTC)
BOUNDS = RetrievalBounds(1, 1, 1, NOW - timedelta(days=1), NOW)
WALK_CUT = RetrievalResult("ok", BOUNDS, limits=("rows", "fan_out", "edges_limit"))


def _standing(*, cut: bool, walk=WALK_CUT, standing=()) -> dict[str, str]:
    seeds = AnchorRead(
        RetrievalAnchors(), RoomFacts("signal", frozenset(), "unit", None), "room", {},
        frozenset(), frozenset(), (), (), {}, whole_unit=True, standing_cut=cut,
        standing=standing,
    )
    blocks, _ = _presentation_order(
        replace(declaration("wake"), presentations=("intentions_and_situations",)),
        seeds, walk, (), NOW,
        claims=RetrievalResult("ok", BOUNDS), zone=HONG_KONG,
    )
    [block] = [block for block in blocks if block.name == "intentions_and_situations"]
    return dict(block.attrs)


def test_no_commitments_reads_empty_even_when_the_walk_was_cut():
    attrs = _standing(cut=False)
    assert attrs.get("status") == "empty" and "limit" not in attrs and "cause" not in attrs


def test_a_cut_commitment_read_says_so():
    attrs = _standing(cut=True)
    assert attrs == {"status": "partial", "limit": "standing_limit"}


def test_a_commitment_that_did_not_come_back_was_not_read_however_full_the_walk():
    walk = WALK_CUT.ended_by(REVISIONS_UNREAD)
    lost = f"standing_unread, {REVISIONS_UNREAD}"
    assert _standing(cut=False, walk=walk, standing=("plan",)) == {
        "status": "partial", "cause": lost}
    assert _standing(cut=True, walk=walk, standing=("plan",)) == {
        "status": "partial", "limit": "standing_limit", "cause": lost}


@pytest.mark.parametrize("lost", [
    SETTLED_UNREAD, DEEDS_UNREAD, LINKS_UNREAD, OCCURRENCES_UNREAD])
def test_of_what_the_walk_lost_the_block_tells_what_it_would_have_shown(lost):
    walk = WALK_CUT.ended_by("aggregate_input_revoked", "questions_unread", lost)
    assert _standing(cut=False, walk=walk) == {"status": "partial", "cause": lost}
