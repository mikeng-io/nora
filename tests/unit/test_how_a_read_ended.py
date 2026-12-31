"""Why a read ended: there is more than fits, or something was not read."""

from datetime import UTC, datetime

import pytest

from nora.memory.domain.query_engine import GraphStop, ending_note, told_apart
from nora.memory.domain.retrieval import RetrievalBounds, RetrievalResult

NOW = datetime(2026, 10, 2, tzinfo=UTC)
READ = RetrievalResult("nothing_found", RetrievalBounds(1, 1, 1, NOW, NOW))


@pytest.mark.parametrize("reason", [
    "rows", "time_window", "claims_rows", GraphStop("range", "candidates").cause,
    GraphStop("edges", "edges").cause, GraphStop("lexical", "breadth").cause])
def test_a_reached_bound_is_a_limit(reason):
    assert told_apart((None, reason, reason)) == ((reason,), None)


@pytest.mark.parametrize("reason", [
    "statement_failed", "query_embedding_failed", "exact_scan_unfinished",
    # Nobody knows which version stands now, and what nobody placed yet is never called a limit.
    GraphStop("revisions", "revision_hops").cause, "something_new"])
def test_everything_else_was_not_read(reason):
    assert told_apart((reason,)) == ((), reason)
    assert READ.ended_by(reason).status == "partial"


def test_what_ended_a_read_adds_up_and_neither_hides_the_other():
    ended = READ.ended_by("rows").ended_by("statement_failed", "depth").ended_by("statement_failed")
    assert (ended.status, ended.limits, ended.cause) == (
        "partial", ("rows", "depth"), "statement_failed")
    assert ending_note(ended.limits, ended.cause) == (
        "There is more than is shown (rows, depth). "
        "Not all of this could be read (statement_failed).")
    assert READ.ended_by() == READ and not ending_note((), None)
