"""A reflection's open intentions carry their own read status, not the memory walk's."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from nora.domain.lineage import RoomFacts
from nora.memory.adapters.pass_anchors import AnchorRead
from nora.memory.adapters.pass_assembly import _presentation_order
from nora.memory.domain.pass_declarations import declaration
from nora.memory.domain.retrieval import RetrievalAnchors, RetrievalBounds, RetrievalResult

NOW = datetime(2026, 10, 2, 10, 48, tzinfo=UTC)
BOUNDS = RetrievalBounds(1, 1, 1, NOW - timedelta(days=1), NOW)
WALK_CUT = RetrievalResult("partial", BOUNDS, limits=("rows", "fan_out"), cause="edges_limit")


def _standing(*, cut: bool) -> dict[str, str]:
    seeds = AnchorRead(
        RetrievalAnchors(), RoomFacts("signal", frozenset(), "unit", None), "room", {},
        frozenset(), frozenset(), (), (), {}, whole_unit=True, standing_cut=cut,
    )
    blocks, _ = _presentation_order(
        replace(declaration("wake"), presentations=("intentions_and_situations",)),
        seeds, WALK_CUT, (), NOW,
        claims=RetrievalResult("ok", BOUNDS),
    )
    [block] = [block for block in blocks if block.name == "intentions_and_situations"]
    return dict(block.attrs)


def test_no_commitments_reads_empty_even_when_the_walk_was_cut():
    attrs = _standing(cut=False)
    assert attrs.get("status") == "empty" and "limit" not in attrs and "cause" not in attrs


def test_a_cut_commitment_read_says_so():
    attrs = _standing(cut=True)
    assert attrs.get("status") == "partial" and attrs.get("cause") == "standing_limit"
